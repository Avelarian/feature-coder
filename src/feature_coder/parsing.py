"""Pure parsing: spec front matter and tickets.md. No I/O."""

from __future__ import annotations

import re

from .models import Spec, Ticket

_FRONT_MATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", re.DOTALL)
_KV_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*)$")
_TICKET_HEAD_RE = re.compile(r"^##\s+(\S+)\s*:\s*(.+?)\s*$", re.MULTILINE)
_FIELD_RE = re.compile(
    r"^\s*(?:-\s*)?(scope|blocked_by|checks|done_when|zone|requires_new_file)\s*:\s*(.+?)\s*$",
    re.MULTILINE,
)


class ParseError(ValueError):
    pass


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def parse_front_matter(text: str) -> tuple[dict[str, str], str]:
    match = _FRONT_MATTER_RE.match(text.strip())
    if not match:
        raise ParseError("spec is missing a --- front matter block")
    meta: dict[str, str] = {}
    for line in match.group(1).splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        kv = _KV_RE.match(line)
        if not kv:
            raise ParseError(f"invalid front matter line: {line!r}")
        meta[kv.group(1)] = _unquote(kv.group(2))
    return meta, match.group(2).strip()


def parse_spec(text: str) -> Spec:
    meta, body = parse_front_matter(text)
    for key in ("spec_id", "title", "status"):
        if key not in meta:
            raise ParseError(f"spec front matter is missing {key!r}")
    return Spec(spec_id=meta["spec_id"], title=meta["title"], status=meta["status"], body=body)


def _parse_list(raw: str) -> tuple[str, ...]:
    raw = raw.strip()
    if raw in ("", "[]", "none", "-"):
        return ()
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    ids = tuple(part.strip().strip("'\"") for part in raw.split(",") if part.strip())
    return ids


def parse_tickets(text: str) -> list[Ticket]:
    """Parse tickets.md: '## <id>: <title>' sections with '- scope:' and '- blocked_by:' fields."""
    meta, body = parse_front_matter(text)
    if meta.get("spec_id") is None:
        raise ParseError("tickets.md front matter is missing 'spec_id'")
    heads = list(_TICKET_HEAD_RE.finditer(body))
    if not heads:
        raise ParseError("tickets.md contains no '## <id>: <title>' sections")
    tickets: list[Ticket] = []
    for index, head in enumerate(heads):
        end = heads[index + 1].start() if index + 1 < len(heads) else len(body)
        section = body[head.end() : end]
        fields = dict(_FIELD_RE.findall(section))
        if "scope" not in fields:
            raise ParseError(f"ticket {head.group(1)!r} is missing a '- scope:' field")
        tickets.append(
            Ticket(
                id=head.group(1),
                title=head.group(2),
                scope=fields["scope"],
                blocked_by=_parse_list(fields.get("blocked_by", "")),
                checks=_parse_list(fields["checks"]) if "checks" in fields else None,
                done_when=fields.get("done_when", ""),
                zone=fields.get("zone", ""),
                requires_new_file=_parse_list(fields.get("requires_new_file", "")),
            )
        )
    ids = [t.id for t in tickets]
    if len(set(ids)) != len(ids):
        raise ParseError(f"duplicate ticket ids: {ids}")
    unknown = {dep for t in tickets for dep in t.blocked_by} - set(ids)
    if unknown:
        raise ParseError(f"blocked_by references unknown tickets: {sorted(unknown)}")
    return tickets


def render_tickets_md(spec_id: str, tickets: list[Ticket]) -> str:
    lines = ["---", f'spec_id: "{spec_id}"', "---", "", "# Tickets", ""]
    for t in tickets:
        blocked = ", ".join(t.blocked_by)
        lines.append(f"## {t.id}: {t.title}")
        lines.append("")
        lines.append(f"- scope: {t.scope}")
        if t.zone:
            lines.append(f"- zone: {t.zone}")
        if t.requires_new_file:
            lines.append(f"- requires_new_file: [{', '.join(t.requires_new_file)}]")
        lines.append(f"- blocked_by: [{blocked}]")
        if t.checks is not None:
            lines.append(f"- checks: [{', '.join(t.checks)}]")
        if t.done_when:
            lines.append(f"- done_when: {t.done_when}")
        lines.append("")
    return "\n".join(lines)
