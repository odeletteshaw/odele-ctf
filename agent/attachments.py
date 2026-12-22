"""Copy input files to a task workspace and format the attachment list."""

from pathlib import Path


def _clean_attachment_name(name: str) -> str:
    """Strip an HTTP Content-Disposition header remnant: 'ret2text"; filename*=UTF-8\\'\\'ret2text'
    -> 'ret2text'. Without this a binary kept under the malformed name can't be exec'd."""
    if '";' in name:
        name = name.split('";', 1)[0]
    return name


def prepare_attachments(workdir: Path, attachment_paths: list[str]) -> tuple[list[Path], str]:
    attachments = []
    if not attachment_paths:
        return [], ""
    lines: list[str] = []
    for path_str in attachment_paths:
        path = Path(path_str)
        name = _clean_attachment_name(path.name)
        data = path.read_bytes()
        dest = workdir / name
        dest.write_bytes(data)
        attachments.append(dest)
        entry = f"  - {name} ({len(data)} bytes)"
        if len(data) <= 8192:
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                text = None
            if text is not None:
                entry += "\n```\n" + text + "\n```"
        lines.append(entry)
    return attachments, (
        "Attached files (also readable via run_python's working directory):\n"
        + "\n".join(lines) + "\n\n"
    )
