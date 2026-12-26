"""Find personal data on a page and paint it out: detectors for text, boxes for text and for what is not text."""
from redaction.detect import ENTITIES, Hit, RuleError, Ruleset, find, load as load_rules, luhn, valid_tw_id
from redaction.names import Names, find_names
from redaction.paint import SizeMismatch, analyze, paint, redact, upright
from redaction.pdf import PdfRefused, is_pdf, merge, open_pages, page_pdf
from redaction.color import red_boxes
from redaction.inpaint import erase
from redaction.plan import (COLOR_KINDS, FILLS, REGION_KINDS, VISION_KINDS, VISUAL, Finding, NoVision, Options,
                            from_vision, is_fill, plan, vision_boxes)

__all__ = ["COLOR_KINDS", "ENTITIES", "FILLS", "REGION_KINDS", "VISION_KINDS", "VISUAL", "Finding", "Hit", "Names", "NoVision", "Options",
           "PdfRefused", "RuleError", "Ruleset", "SizeMismatch", "analyze", "erase", "find", "find_names", "from_vision", "is_fill", "is_pdf", "luhn", "merge",
           "load_rules", "open_pages", "page_pdf", "paint", "plan", "red_boxes", "redact", "upright", "valid_tw_id", "vision_boxes"]
