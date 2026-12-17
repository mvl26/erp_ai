import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import NamedTuple

import frappe
from frappe.utils import strip_html

from erp_ai.constants import CATEGORIES, CLASSIFICATION_FIELDS, CONFIDENCE_VALUES

PRIORITIES = ("Low", "Medium", "High", "Urgent")
PRIORITY_URGENT = "Urgent"
SCORE_VALUES = (1, 2, 3)
SCORE_REASON_MAX_WORDS = 25
# AC-22 (D-14), U1.md:249-253: do_tin_cay_pct is a whole number in this range; anything else is a parse error.
CONFIDENCE_PCT_MIN = 0
CONFIDENCE_PCT_MAX = 100


class ConfidenceBand(NamedTuple):
	low: int
	high: int
	word: str


_HIGH, _MEDIUM, _LOW = CONFIDENCE_VALUES
# CHG-025: the scale of do_tin_cay_pct, high to low. CLASSIFY_PROMPT states the same bands to the model, the word is
# read from them here, and the report ERP AI Accuracy groups by them. 70 (the default threshold) and 50 (the one in
# use) are band edges, so a threshold always cuts between two bands.
CONFIDENCE_BANDS = (
	ConfidenceBand(90, 100, _HIGH),
	ConfidenceBand(80, 89, _HIGH),
	ConfidenceBand(70, 79, _MEDIUM),
	ConfidenceBand(50, 69, _MEDIUM),
	ConfidenceBand(0, 49, _LOW),
)
# The guide spells the tag "[GẬP]"; "[GẤP]" is the standard spelling. Accept both.
URGENT_TAGS = ("[GẤP]", "[GẬP]")
# AC-28 (design.md:409): the split question lists at most 10 requests, each cut to 200 characters.
SPLIT_MAX_REQUESTS = 10
SPLIT_REQUEST_MAX_CHARS = 200
# ADR-049 with CHG-014: the ticket's label (`nhan`): at most one, one line of 2-40 characters that Frappe's comma-separated tag
# column and the tag chips keep as typed.
LABELS_MAX = 1
LABEL_MIN_CHARS, LABEL_MAX_CHARS = 2, 40
_LABEL = re.compile(r"^[\w &()+./#-]+$")
# CHG-018: the description of a new tag (`mo_ta_nhan`) goes to the tag table and to later classify requests, which
# read this many characters of a description (prompts.TAG_DESCRIPTION_MAX_CHARS).
LABEL_DESCRIPTION_MAX_CHARS = 200

# D-8: ticket_type = category name; agent_group and priority per guide 16.1-16.2.
DEFAULT_CATEGORY_MAPPING = {
	"A": {"ticket_type": "Sự cố & lỗi hệ thống", "agent_group": "IT", "priority": "High"},
	"B": {"ticket_type": "Quản trị & cấu hình hệ thống", "agent_group": "IT", "priority": "Medium"},
	"C": {"ticket_type": "Phát triển tính năng & tự động hóa", "agent_group": "IT", "priority": "Medium"},
	"D": {"ticket_type": "Chuẩn hóa dữ liệu & quy trình trên ERP", "agent_group": "", "priority": "Medium"},
	"E": {"ticket_type": "Công việc nghiệp vụ ngoài IT", "agent_group": "", "priority": ""},
	"F": {"ticket_type": "Câu hỏi, phiếu nhiễu", "agent_group": "IT", "priority": "Low"},
}

# Guide 16.1, "Dấu hiệu nhận biết" column: the description of the ticket type a fresh site gets for each category.
CATEGORY_TYPE_DESCRIPTIONS = {
	"A": '"lỗi", "mất", "không hiển thị", có mã chứng từ cụ thể, người dùng bị chặn việc',
	"B": "Tạo tài khoản, phân quyền, thêm trường, cấu hình tham số/ngày nghỉ/ngôn ngữ, chặn validation",
	"C": '"xây dựng", "tích hợp", "bot", "tự động", "dashboard"; phạm vi nhiều ngày, cần BA',
	"D": '"bổ sung", "chuẩn hóa", "đưa lên ERP", "rà soát"; đầu vào là dữ liệu nghiệp vụ của phòng ban',
	"E": "Việc của HCNS, Kế toán, Mua hàng; không cần thay đổi hệ thống",
	"F": "Tiêu đề rỗng/không rõ, phiếu test, hỏi cách dùng",
}

_FENCE = re.compile(r"^```(?:json)?[ \t]*\n?(.*?)\n?```$", re.DOTALL)


@dataclass(frozen=True)
class Classification:
	category: str
	reason: str = ""
	team: str | None = None
	priority: str | None = None
	needs_split: bool = False
	requests: list = field(default_factory=list)
	complexity: int = 0
	importance: int = 0
	score_reason: str = ""
	department: str | None = None
	# None = unknown (direct builders such as set_classification); never 0 for unknown (design-w0-fixes-2.md section 1).
	confidence_pct: int | None = None
	labels: tuple[str, ...] = ()
	# CHG-018: the model's description of its label, for a tag outside the table; the runner keeps it only when the
	# label becomes a new tag of the table
	label_description: str = ""

	@property
	def confidence(self) -> str:
		"""The word of `confidence_pct`, "" when it is unknown: one source, so the two never disagree (CHG-025)."""
		band = confidence_band(self.confidence_pct)
		return band.word if band else ""


def confidence_band(pct) -> ConfidenceBand | None:
	"""The band of a whole number 0..100; None for anything else (-1 and None are "unknown")."""
	if type(pct) is not int:
		return None
	return next((band for band in CONFIDENCE_BANDS if band.low <= pct <= band.high), None)


def _load_json_object(text):
	"""Parse a JSON object from plain text or from one ```json fence; None when it is not one."""
	if not isinstance(text, str):
		return None
	body = text.strip()
	fenced = _FENCE.match(body)
	if fenced:
		body = fenced.group(1).strip()
	try:
		data = json.loads(body)
	except (ValueError, RecursionError):
		return None
	return data if isinstance(data, dict) else None


def _read_scores(data):
	"""(complexity, importance, reason): a bad score in the pair means no score at all (D-4)."""
	complexity = data.get("do_phuc_tap")
	importance = data.get("do_quan_trong")
	for score in (complexity, importance):
		if type(score) is not int or score not in SCORE_VALUES:
			return 0, 0, ""
	reason = data.get("ly_do_diem")
	if not isinstance(reason, str):
		reason = ""
	return complexity, importance, " ".join(reason.split()[:SCORE_REASON_MAX_WORDS])


def clean_label(value) -> str | None:
	"""A label as the ticket keeps it: NFC, whitespace runs one space, LABEL_MIN_CHARS..LABEL_MAX_CHARS characters of
	_LABEL; None for anything else (ADR-049)."""
	if not isinstance(value, str):
		return None
	label = " ".join(unicodedata.normalize("NFC", value).split())
	if not LABEL_MIN_CHARS <= len(label) <= LABEL_MAX_CHARS or not _LABEL.match(label):
		return None
	return label


def _read_labels(data) -> tuple[str, ...]:
	"""The first LABELS_MAX good labels of `nhan`, a repeat (any case) left out; a bad one is dropped, not the rest."""
	raw = data.get("nhan")
	if not isinstance(raw, list):
		return ()
	labels = {}
	for item in raw:
		if (label := clean_label(item)) and label.casefold() not in labels:
			labels[label.casefold()] = label
	return tuple(labels.values())[:LABELS_MAX]


def _read_label_description(data) -> str:
	"""`mo_ta_nhan` without HTML, on one line, cut to LABEL_DESCRIPTION_MAX_CHARS; "" when it is not text (CHG-018)."""
	raw = data.get("mo_ta_nhan")
	if not isinstance(raw, str):
		return ""
	return " ".join(strip_html(raw).split())[:LABEL_DESCRIPTION_MAX_CHARS]


def parse_classification(text: str) -> Classification | None:
	"""Read the model's classification reply. Never raises; None when it cannot be trusted."""
	data = _load_json_object(text)
	if data is None:
		return None
	category = data.get("dau_muc")
	if not isinstance(category, str) or category not in CATEGORIES:
		return None
	confidence_pct = data.get("do_tin_cay_pct")
	if type(confidence_pct) is not int or not CONFIDENCE_PCT_MIN <= confidence_pct <= CONFIDENCE_PCT_MAX:
		return None
	reason = data.get("ly_do")
	team = data.get("nhom")
	priority = data.get("uu_tien")
	requests = data.get("cac_yeu_cau")
	complexity, importance, score_reason = _read_scores(data)
	department = data.get("bo_phan")
	return Classification(
		category=category,
		reason=reason if isinstance(reason, str) else "",
		team=team if isinstance(team, str) else None,
		priority=priority if isinstance(priority, str) and priority in PRIORITIES else None,
		needs_split=data.get("can_tach") is True,
		requests=[r for r in requests if isinstance(r, str)] if isinstance(requests, list) else [],
		complexity=complexity,
		importance=importance,
		score_reason=score_reason,
		department=department if isinstance(department, str) else None,
		confidence_pct=confidence_pct,
		labels=_read_labels(data),
		label_description=_read_label_description(data),
	)


def split_request_comment(classification) -> str | None:
	"""AC-28: the comment asking the creator whether to split a merged ticket; None when there is nothing to ask.

	Whitespace runs collapse to one space, blank requests are dropped; n counts what is left
	(design-w0-fixes-2.md 5b). At most 10 are listed, the rest are counted on one line.
	"""
	if classification is None or not classification.needs_split:
		return None
	requests = [" ".join(r.split()) for r in classification.requests]
	requests = [r for r in requests if r]
	if len(requests) < 2:
		return None
	listed = [r[:SPLIT_REQUEST_MAX_CHARS] for r in requests[:SPLIT_MAX_REQUESTS]]
	lines = [f"Phiếu này có vẻ gồm {len(requests)} yêu cầu:"]
	lines += [f"{number}. {request}" for number, request in enumerate(listed, start=1)]
	if len(requests) > SPLIT_MAX_REQUESTS:
		lines.append(f"… và {len(requests) - SPLIT_MAX_REQUESTS} yêu cầu khác không liệt kê.")
	lines.append("Anh/chị xác nhận có muốn tách thành các phiếu riêng không? Bot không tự tách phiếu.")
	return "\n".join(lines)


def _mapping_error(raw):
	"""Return a specific message when raw is not a valid category_mapping, else None."""
	if not isinstance(raw, str) or not raw.strip():
		return "Ánh xạ đầu mục rỗng hoặc không phải văn bản JSON"
	try:
		data = json.loads(raw)
	except ValueError:
		return "Ánh xạ đầu mục không phải JSON hợp lệ"
	if not isinstance(data, dict):
		return "Ánh xạ đầu mục phải là một object JSON"
	for category, entry in data.items():
		if category not in CATEGORIES:
			return f"Đầu mục '{category}' không hợp lệ, chỉ nhận {', '.join(CATEGORIES)}"
		if not isinstance(entry, dict):
			return f"Đầu mục '{category}' phải là object có các khóa {', '.join(CLASSIFICATION_FIELDS)}"
		for key, value in entry.items():
			if key not in CLASSIFICATION_FIELDS:
				return f"Đầu mục '{category}' có khóa lạ '{key}', chỉ nhận {', '.join(CLASSIFICATION_FIELDS)}"
			if not isinstance(value, str):
				return f"Đầu mục '{category}', khóa '{key}' phải là chuỗi"
	return None


def validate_mapping(raw) -> None:
	"""Raise frappe.ValidationError with a specific message when raw is a bad category_mapping."""
	error = _mapping_error(raw)
	if error:
		frappe.throw(error)


# A broken `ai_created_labels` record reads fail-closed: every classification field counts as typed by the person.
EVERY_FIELD_HUMAN = dict.fromkeys(CLASSIFICATION_FIELDS, True)


def created_labels(raw: str | None) -> dict:
	"""The classification fields a person typed at creation, read from `ai_created_labels`; empty → {}.

	Broken JSON, a value that is not a dict or a key outside CLASSIFICATION_FIELDS → all three (fail-closed);
	the caller logs the warning, it knows the ticket. Here, not in write_ticket, so `policy` can read it (CHG-023).
	"""
	if not raw:
		return {}
	try:
		labels = json.loads(raw)
	except (TypeError, ValueError):
		return dict(EVERY_FIELD_HUMAN)
	if not isinstance(labels, dict) or not set(labels) <= set(CLASSIFICATION_FIELDS):
		return dict(EVERY_FIELD_HUMAN)
	return labels


def load_mapping(raw) -> dict:
	"""Parse category_mapping; a bad schema gives {} (validate_mapping already blocks it on save)."""
	if _mapping_error(raw):
		return {}
	return json.loads(raw)
