"""What callers get back: the job's state, and its text as JSON, plain text or Markdown.
Standard library only.
"""
from __future__ import annotations

import json
import re

# characters that would turn a line of recognised text into a heading, list, quote or table
_MARKDOWN = re.compile(r"^(\s*)([#>*+\-|]|\d+(?=[.)]))")
# an uncertain place, as the engines write it
_MARK = re.compile(r"⟦[^⟦⟧]*⟧")


def to_check(result: dict) -> list[dict]:
    """What a person still has to check on one page: [{line, text, bbox}].

    Results with lines (the CTC readers) list the lines left in dispute, covered, or contradicted by another amount or date. Results of the full model have no
    lines: every ⟦…⟧ in the text is listed with its surroundings, and so is a reading that did not end
    properly (line 0).
    """
    if "lines" in result:
        return [{"line": index, "text": line["marked"], "bbox": line["bbox"]}
                for index, line in enumerate(result["lines"], 1) if line.get("status") == "review" or "contradicted" in line]
    places = [{"line": index, "text": line[max(0, found.start() - 20):found.end() + 20], "bbox": None}
              for index, line in enumerate(result.get("text", "").split("\n"), 1) for found in _MARK.finditer(line)]
    if result.get("stop", "eos") != "eos":
        places.append({"line": 0, "bbox": None,
                       "text": f"the reading did not finish (stop={result['stop']}); compare with the page"})
    return places


def document(job: dict, pages: list[dict]) -> dict:
    count = {status: sum(p["status"] == status for p in pages) for status in ("completed", "failed")}
    return {
        "id": job["id"], "object": "document", "status": job["status"], "model": job["model"], "task": job["task"],
        "filename": job["filename"], "bytes": job["bytes"],
        "pages": {"total": job["pages"], **count},
        "page_status": [{"page": p["number"], "status": p["status"], "review_lines": p["review"], "error": p["error"]}
                        for p in pages],
        "review_lines": sum(p["review"] for p in pages),
        "error": job["error"],
        "created_at": int(job["created"]), "updated_at": int(job["updated"]), "expires_at": int(job["expires"]),
    }


def _read(pages: list[dict]) -> list[dict]:
    return [{**(json.loads(p["result"]) if p["result"] else {}),
             "page": p["number"], "status": p["status"], "error": p["error"]} for p in pages]


def as_json(job: dict, pages: list[dict]) -> dict:
    read = _read(pages)
    review = [{"page": page["page"], **place} for page in read for place in to_check(page)]
    return {"id": job["id"], "object": "document.result", "status": job["status"], "model": job["model"],
            "task": job["task"], "error": job["error"], "pages": read, "review": review}


def as_text(pages: list[dict]) -> str:
    """Pages are separated by a form feed, as pdftotext does; a failed page is left empty."""
    return "\f".join(page.get("text", "") for page in _read(pages))


def as_markdown(job: dict, pages: list[dict]) -> str:
    sections = []
    for page in _read(pages):
        body = [f"## 第 {page['page']} 頁"]
        if page["status"] != "completed":
            body.append(f"> 本頁未完成：{page['error'] or page['status']}")
        elif job["task"] == "markdown":
            body.append(page.get("text", ""))  # already Markdown
        elif page.get("text"):
            # two trailing spaces keep one recognised line per rendered line
            body.append("  \n".join(_MARKDOWN.sub(_escape, line) for line in page["text"].split("\n")))
        if page.get("review"):
            body.append(f"> 本頁有 {page['review']} 處待覆核（不確定的字以 `⟦甲|乙⟧` 標記；被印章、紙張蓋到或金額日期對不上的行不一定有標記）。")
        sections.append("\n\n".join(body))
    return "\n\n".join(sections) + "\n"


def _escape(match: re.Match) -> str:
    indent, mark = match.groups()
    # a number keeps its digits; the backslash goes before the dot that follows
    return f"{indent}{mark}\\" if mark[0].isdigit() else f"{indent}\\{mark}"
