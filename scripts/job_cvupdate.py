"""Keep the tenure sentence in the CV PDFs current.

Only the words that changed are rewritten inside the PDF, so fonts, layout, links and
attached pages stay as they are. A file is replaced only when its text afterwards is the
old text with the new tenure and nothing else, and the originals are zipped first.
Files under ``Monthly_Updates`` are records of what was sent and are never rewritten.

    HUB cv-update --agent <tool> --library <folder>              (reports only)
    HUB cv-update --agent <tool> --library <folder> --apply yes  (rewrites)

``HUB`` is ``python -m scripts.job_hub --board <board>``.

The rule is ``tenure`` in ``hub/cv_rules.json``. With ``"auto_update": true`` there,
``daily --library <folder>`` does this by itself when a new month is due.
"""

from __future__ import annotations

import os
import re
import zipfile
from datetime import date
from io import BytesIO
from pathlib import Path

from scripts.agent_bridge import BridgeError
from scripts.job_rules import is_record, tenure_found, tenure_sentences, tenure_span

TEXT_OPERATORS = (b"Tj", b"TJ", b"'", b'"')


class CvError(BridgeError):
    """Why one file was left as it was."""


def _squash(text: str) -> str:
    return " ".join(text.split())


def _text(data: bytes) -> tuple[list[str], list[str]]:
    """Page texts and link addresses, to compare a file before and after."""
    from pypdf import PdfReader

    pages, links = [], []
    for page in PdfReader(BytesIO(data)).pages:
        pages.append(_squash(page.extract_text() or ""))
        for note in page.get("/Annots") or []:
            action = note.get_object().get("/A")
            if action and action.get_object().get("/URI"):
                links.append(str(action.get_object()["/URI"]))
    return pages, links


def _like(found: str, new: str) -> str:
    """Give the new words the first letter case of the words they replace."""
    return new[:1].upper() + new[1:] if found[:1].isupper() else new


def _strings(operands: list, operator: bytes) -> tuple[list, list[int]]:
    """The operand list of one text operator and the positions of its strings."""
    if operator == b"TJ":
        items = operands[0]
    else:
        items = operands
    spots = [i for i, item in enumerate(items) if hasattr(item, "original_bytes")]
    return items, spots


def _decode(item) -> str:
    return item.original_bytes.decode("cp1252", errors="replace")


def _font_letters(font, drawn: set[str], new: str) -> None:
    """Stop when the embedded font is not known to hold a letter the new words need."""
    if font is None or font.get("/Encoding") != "/WinAnsiEncoding":
        raise CvError("the font's encoding is not supported")
    widths = font.get("/Widths")
    first = font.get("/FirstChar")
    for letter in new:
        if letter not in drawn:
            raise CvError(f"the letter {letter!r} is not in that font")
        if widths is not None and first is not None:
            code = letter.encode("cp1252")[0]
            table = widths.get_object()
            if not (first <= code < first + len(table)) or not table[code - first]:
                raise CvError(f"the letter {letter!r} has no width in that font")


def _narrowed(font, old: str, new: str) -> float:
    """How much shorter the new words are, in thousandths of the font size."""
    widths, first = font.get("/Widths"), font.get("/FirstChar")
    if widths is None or first is None:
        return 0.0
    table = widths.get_object()

    def width(words: str) -> float:
        codes = words.encode("cp1252", errors="replace")
        return sum(float(table[c - first]) for c in codes if first <= c < first + len(table))

    return width(old) - width(new)


def _respace(items: list, narrowed: float) -> list:
    """Keep a justified line's right edge: share the freed width between its word gaps.

    Lines with real space characters are left aligned and are not touched.
    """
    from pypdf.generic import FloatObject

    if any(" " in _decode(i) for i in items if hasattr(i, "original_bytes")):
        return items
    gaps = [n for n, i in enumerate(items) if not hasattr(i, "original_bytes") and i <= -150]
    if len(gaps) < 3:
        return items
    for n in gaps:
        items[n] = FloatObject(round(float(items[n]) - narrowed / len(gaps), 3))
    return items


def _replace_in(items: list, spots: list[int], start: int, old: str, new: str) -> list:
    """Swap ``old`` (found at ``start`` across the strings) for ``new``, keeping the kerning.

    Only the letters that differ are touched.
    """
    from pypdf.generic import ByteStringObject

    head = 0
    while head < min(len(old), len(new)) and old[head] == new[head]:
        head += 1
    tail = 0
    while tail < min(len(old), len(new)) - head and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    cut_from, cut_to = start + head, start + len(old) - tail
    added = new[head : len(new) - tail]
    result, offset, placed = [], 0, False
    for index, item in enumerate(items):
        if index not in spots:
            # A spacing number between letters that are both removed goes with them.
            if not (cut_from < offset < cut_to):
                result.append(item)
            continue
        text = _decode(item)
        begin, end = offset, offset + len(text)
        offset = end
        keep_left = text[: max(0, min(len(text), cut_from - begin))]
        keep_right = text[max(0, min(len(text), cut_to - begin)) :]
        middle = ""
        # Letters added after kept ones join the string that ends there; a replaced word
        # starts in the string that held its first letter, not at the end of the one before.
        after_kept = cut_from == cut_to and head
        holds = begin < cut_from <= end if after_kept else begin <= cut_from < end
        if not placed and holds:
            middle, placed = added, True
        value = keep_left + middle + keep_right
        if value == text:
            result.append(item)
        elif value:
            result.append(ByteStringObject(value.encode("cp1252")))
    return result


def _edits(match: re.Match, new: str) -> list[tuple[int, str, str]]:
    """``(position, old words, new words)`` for each part of the duration that changes."""
    found = [k for k in range(2, match.re.groups + 1) if match[k] is not None]
    words = new.split()
    if len(found) == len(words):
        return [
            (match.start(k), match[k], _like(match[k], word))
            for k, word in zip(found, words, strict=True)
            if match[k].casefold() != word.casefold()
        ]
    old = match["span"]
    if "\n" in old or old.split() != [match[k] for k in found]:
        raise CvError("the sentence changes length where it cannot be rewritten safely")
    return [(match.start("span"), old, _like(old, new))]


def _reworded(page: str, sentences: list[re.Pattern], new: str) -> str:
    """The page text as it should read afterwards: only the sentence's duration changes."""
    spots = {match.span("span") for pattern in sentences for match in pattern.finditer(page)}
    for start, end in sorted(spots, reverse=True):
        if page[start:end].casefold() != new.casefold():
            page = page[:start] + _like(page[start:end], new) + page[end:]
    return page


def _rewrite_page(stream, fonts: dict, sentences: list[re.Pattern], new: str) -> int:
    """Change the duration in one page's drawing commands. Returns how many sentences changed."""
    from pypdf.generic import ArrayObject

    drawn: dict[str, set[str]] = {}
    lines: list[dict] = []
    font_name, offset = "", 0
    for number, (operands, operator) in enumerate(stream.operations):
        if operator == b"Tf":
            font_name = str(operands[0])
        if operator not in TEXT_OPERATORS:
            continue
        items, spots = _strings(operands, operator)
        text = "".join(_decode(items[i]) for i in spots)
        drawn.setdefault(font_name, set()).update(text)
        lines.append(
            {"number": number, "items": list(items), "operator": operator, "font": font_name,
             "start": offset, "end": offset + len(text)}
        )  # fmt: skip
        offset += len(text) + 1
    page_text = "\n".join(
        "".join(_decode(i) for i in line["items"] if hasattr(i, "original_bytes")) for line in lines
    )
    matches = {m.start("span"): m for pattern in sentences for m in pattern.finditer(page_text)}
    changed, touched = 0, {}
    # Right to left, so earlier positions stay valid.
    for _start, match in sorted(matches.items(), reverse=True):
        edits = _edits(match, new)
        changed += bool(edits)
        for position, old_words, new_words in reversed(edits):
            line = next((n for n in lines if n["start"] <= position < n["end"]), None)
            if line is None or position + len(old_words) > line["end"]:
                raise CvError("a word of the sentence is split between two lines")
            font = fonts.get(line["font"])
            font = font.get_object() if font else None
            _font_letters(font, drawn.get(line["font"], set()), new_words)
            items = line["items"]
            spots = [i for i, item in enumerate(items) if hasattr(item, "original_bytes")]
            items = _replace_in(items, spots, position - line["start"], old_words, new_words)
            if line["operator"] == b"TJ":
                items = _respace(items, _narrowed(font, old_words, new_words))
            line["items"] = items
            touched[line["number"]] = line
    for number, line in touched.items():
        operator = line["operator"]
        operands = [ArrayObject(line["items"])] if operator == b"TJ" else line["items"]
        stream.operations[number] = (operands, operator)
    return changed


def rewrite(data: bytes, sentences: list[re.Pattern], new: str) -> bytes:
    """The same PDF with the duration in ``sentences`` changed to ``new``.

    Raises ``CvError`` if unsure.
    """
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import ContentStream

    writer = PdfWriter(clone_from=PdfReader(BytesIO(data)))
    changed = 0
    for page in writer.pages:
        contents = page.get_contents()
        if contents is None:
            continue
        stream = ContentStream(contents, writer)
        fonts = page["/Resources"].get_object().get("/Font")
        found = _rewrite_page(stream, fonts.get_object() if fonts else {}, sentences, new)
        if found:
            page.replace_contents(stream)
            page.compress_content_streams()
            changed += found
    if not changed:
        raise CvError("the tenure sentence was not found in the drawing commands")
    out = BytesIO()
    writer.write(out)
    result = out.getvalue()
    before, links = _text(data)
    after, links_after = _text(result)
    expected = [_reworded(page, sentences, new) for page in before]
    if after != expected or links_after != links:
        raise CvError("the rewritten file did not match the original")
    return result


def library_files(library: Path) -> list[Path]:
    return [
        path
        for path in sorted(library.rglob("*.pdf"))
        if not is_record(path.relative_to(library).as_posix())
    ]


def plan(library: Path, rule: dict, today: date) -> dict:
    """What each CV states now, what it should state, and the new bytes. Writes nothing."""
    target = tenure_span(rule, today)
    current, changes, skipped = 0, [], []
    for path in library_files(library):
        name = path.relative_to(library).as_posix()
        try:
            data = path.read_bytes()
            found = tenure_found(rule, " ".join(_text(data)[0]))
            if found == target:
                current += 1
                continue
            if not found:
                raise CvError("no tenure sentence")
            changes.append((name, path, data, rewrite(data, tenure_sentences(rule), target), found))
        except CvError as reason:
            skipped.append({"cv": name, "why": str(reason)})
        except Exception as error:  # one broken file must not stop the others
            skipped.append({"cv": name, "why": f"unreadable: {type(error).__name__}"})
    return {"target": target, "current": current, "changes": changes, "skipped": skipped}


def _backup(library: Path, changes: list, today: date) -> Path:
    """Zip the originals before any of them is replaced, and check the zip reads back."""
    folder = library / "Monthly_Updates" / f"{today:%Y-%m}"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"CVs_before_update_{today:%Y-%m-%d}.zip"
    number = 1
    while target.exists():
        number += 1
        target = folder / f"CVs_before_update_{today:%Y-%m-%d}_{number}.zip"
    with zipfile.ZipFile(target, "x", zipfile.ZIP_DEFLATED) as archive:
        for name, _path, data, _new, _found in changes:
            archive.writestr(name, data)
    with zipfile.ZipFile(target) as archive:
        for name, _path, data, _new, _found in changes:
            if archive.read(name) != data:
                raise CvError("the backup did not read back; nothing was changed")
    return target


def update(library: Path, rule: dict, today: date, apply: bool = False) -> dict:
    """Report, or with ``apply`` rewrite, every CV whose tenure sentence is out of date."""
    result = plan(library, rule, today)
    changes = result.pop("changes")
    result["out_of_date"] = len(changes)
    result["examples"] = [{"cv": c[0], "from": c[4]} for c in changes[:5]]
    result["updated"] = 0
    if apply and changes:
        result["backup"] = _backup(library, changes, today).relative_to(library).as_posix()
        for name, path, _data, new, _found in changes:
            draft = path.with_name(path.name + ".tmp")
            try:
                draft.write_bytes(new)
                os.replace(draft, path)
            except OSError as error:  # open in a viewer or still syncing: try next time
                draft.unlink(missing_ok=True)
                why = f"could not be saved: {type(error).__name__}"
                result["skipped"].append({"cv": name, "why": why})
                continue
            result["updated"] += 1
    return result


def run(board: Path, agent: str, library: Path, apply: bool, today: date | None = None) -> dict:
    """``update`` with the owner's rule, and one line in the history when files changed."""
    from scripts import job_hub

    job_hub._agent(agent)
    rule = job_hub.load(board, "cv_rules.json", {}).get("tenure")
    if not rule:
        raise BridgeError("hub/cv_rules.json has no tenure rule.")
    if not library.is_dir():
        raise BridgeError("The CV library folder does not exist.")
    with job_hub.locked(board, "cv-update"):
        result = update(library, rule, today or date.today(), apply)
    if result["updated"]:
        detail = f"Updated {result['updated']} CVs to {result['target']}."
        job_hub.log(board, agent, "cv-update", detail)
    return result
