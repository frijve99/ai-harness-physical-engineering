"""Scoped input inspection and session output tools."""

import json
import os
from datetime import datetime
from tempfile import NamedTemporaryFile
from uuid import uuid4
from pathlib import Path


def schema(name, description, properties, required):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required,
                       "additionalProperties": False},
    }}


TOOLS = [
    schema("list_files", "List a directory. A trailing slash indicates a folder.",
           {"path": {"type": "string", "description": "Relative directory, default ."}}, []),
    schema("read_text", "Read up to 12000 UTF-8 characters. Use next_offset to continue.",
           {"path": {"type": "string"}, "source": {"type": "string", "enum": ["input", "output"]}, "offset": {"type": "integer", "minimum": 0}}, ["path"]),
    schema("search_text", "Find literal text (case-insensitive) in a UTF-8 input file or directory. "
           "Returns up to 50 matching lines with one-based line numbers and excerpts.",
           {"query": {"type": "string"}, "path": {"type": "string"}}, ["query"]),
    schema("write_text", "Save UTF-8 content. The default destination is the session output folder. "
           "Use destination=workspace for a file in the current directory. Workspace writes and "
           "updates to existing outputs require approval. Use the returned source to reopen the file.",
           {"path": {"type": "string"}, "content": {"type": "string"},
            "destination": {"type": "string", "enum": ["output", "workspace"]}}, ["path", "content"]),
    schema("edit_text", "With approval, replace one exact, unique passage in an existing UTF-8 file. "
           "Choose workspace for a file in the current directory or output for this session's output. "
           "An empty new_text deletes the matched passage.",
           {"path": {"type": "string"}, "old_text": {"type": "string", "minLength": 1},
            "new_text": {"type": "string"},
            "destination": {"type": "string", "enum": ["output", "workspace"]}},
           ["path", "old_text", "new_text", "destination"]),
]


def top_level_file(root: Path, path: Path) -> bool:
    return (path.parent == root and not path.name.startswith(".")
            and path.resolve() == path and path.is_file())


def new_output_dir() -> Path:
    # Create the directory on first write, keeping read-only sessions lightweight.
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    return Path.cwd().resolve() / "outputs" / f"{timestamp}_{uuid4().hex[:12]}"


def visible_input(path, root, excluded):
    resolved = path.resolve()
    return resolved.is_relative_to(root) and not (excluded and resolved.is_relative_to(excluded))


def search_text(root, target, query, top_level_only, excluded):
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Specify nonempty search text.")
    if target.is_file():
        files = [target]
    elif target.is_dir():
        candidates = target.iterdir() if top_level_only else target.rglob("*")
        files = (p for p in candidates if visible_input(p, root, excluded) and p.is_file()
                 and (not top_level_only or top_level_file(root, p)))
    else:
        raise ValueError("Search path does not exist.")
    matches = []
    skipped = 0
    needle = query.casefold()
    for file in files:
        file_matches = []
        try:
            with file.open(encoding="utf-8-sig") as stream:
                for number, line in enumerate(stream, 1):
                    if "\x00" in line:
                        raise ValueError("Binary file")
                    index = line.casefold().find(needle)
                    if index >= 0:
                        start = max(0, index - 80)
                        file_matches.append({"path": file.relative_to(root).as_posix(), "line": number,
                                             "text": line[start:start + 320].rstrip("\r\n")})
                        if len(matches) + len(file_matches) > 50:
                            return {"matches": (matches + file_matches)[:50], "truncated": True,
                                    "skipped_files": skipped}
        except (OSError, ValueError):
            skipped += 1
            continue
        matches.extend(file_matches)
    return {"matches": matches, "truncated": False, "skipped_files": skipped}


def save_text(target, content, *, previous):
    if not isinstance(content, str):
        raise ValueError("Specify text content.")
    data = content.encode("utf-8")
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, delete=False) as temp:
        temp_path = Path(temp.name)
    try:
        temp_path.write_bytes(data)
        if temp_path.read_bytes() != data:
            raise ValueError("Could not verify the saved content.")
        if previous is None:
            try:
                os.link(temp_path, target)
            except FileExistsError:
                raise ValueError("The file appeared before saving. Request approval to update it.")
        else:
            if target.read_bytes() != previous:
                raise ValueError("The file changed during approval. Read it again before updating.")
            os.replace(temp_path, target)
    finally:
        temp_path.unlink(missing_ok=True)
    return len(data)


def run_tool(root: Path, name: str, arguments: str, *, top_level_only: bool = False,
             output_dir: Path | None = None, approve_write=None) -> str:
    try:
        args = json.loads(arguments)
        writing = name in ("write_text", "edit_text")
        if not isinstance(args, dict) or not (writing or name in ("list_files", "read_text", "search_text")):
            raise ValueError("Invalid tool call.")
        path = Path(args.get("path", "."))
        if path.anchor or ":" in str(path) or path.is_reserved():
            raise ValueError("Use a relative input path.")
        use_output = writing or (name == "read_text" and args.get("source") == "output")
        excluded = None
        if output_dir and output_dir.parent == Path.cwd().resolve() / "outputs":
            excluded = output_dir.parent.resolve()
        if use_output:
            if output_dir is None or ".." in path.parts or path == Path("."):
                raise ValueError("Specify a relative output file.")
            if any(part.endswith((".", " ")) or Path(part).is_reserved() for part in path.parts):
                raise ValueError("Invalid output filename.")
            destination = args.get("destination", "output")
            if destination not in ("output", "workspace"):
                raise ValueError("Choose output or workspace.")
            workspace_write = writing and destination == "workspace"
            if workspace_write:
                if root != Path.cwd().resolve() or len(path.parts) != 1 or path.name.startswith("."):
                    raise ValueError("Workspace writes require a visible filename in the launch folder with that folder selected as input.")
            else:
                root = output_dir
            top_level_only = False
        if top_level_only:
            if name == "list_files" and path == Path("."):
                return json.dumps(sorted(p.name for p in root.iterdir() if top_level_file(root, p)))
            if not (name == "search_text" and path == Path(".")) and not top_level_file(root, root / path):
                raise ValueError("Choose a visible file in the current folder or start with --input-dir.")
        target = (root / path).resolve()
        if not visible_input(target, root, None if use_output else excluded):
            raise ValueError("Path outside the input directory.")
        if writing:
            if target != root / path or target.is_dir():
                raise ValueError("Specify a regular file path without links.")
            previous = target.read_bytes() if target.exists() else None
            before = previous.decode("utf-8") if previous is not None else None
            if before is not None and "\x00" in before:
                raise ValueError("Choose a UTF-8 text file.")
            if name == "edit_text":
                if before is None:
                    raise ValueError("Choose an existing file to edit.")
                old, new = args.get("old_text"), args.get("new_text")
                if not isinstance(old, str) or not old or not isinstance(new, str):
                    raise ValueError("Supply nonempty old_text and a new_text string.")
                start = before.find(old)
                if start < 0 or before.find(old, start + 1) >= 0:
                    raise ValueError("old_text must match exactly once. Read the file and choose a unique passage.")
                content = before[:start] + new + before[start + len(old):]
            else:
                content = args.get("content")
                if not isinstance(content, str):
                    raise ValueError("Specify text content.")
            if workspace_write or previous is not None:
                if approve_write is None or approve_write(target, content, before) is not True:
                    return json.dumps({"status": "denied", "error": "File write was not approved."})
            return json.dumps({"path": path.as_posix(), "saved_path": str(target),
                               "source": "input" if workspace_write else "output",
                               "bytes": save_text(target, content, previous=previous)})
        if name == "search_text":
            return json.dumps(search_text(root, target, args.get("query"), top_level_only, excluded))
        if name == "list_files":
            entries = sorted(p.name + ("/" if p.is_dir() else "") for p in target.iterdir()
                             if visible_input(p, root, excluded))
            return json.dumps(entries)
        offset = args.get("offset", 0)
        if type(offset) is not int or offset < 0 or not target.is_file():
            raise ValueError("Specify a file and a nonnegative character offset.")
        with target.open(encoding="utf-8-sig") as stream:
            remaining = offset
            while remaining:
                chunk = stream.read(min(remaining, 12000))
                if not chunk:
                    break
                remaining -= len(chunk)
            data = stream.read(12001)
        if "\x00" in data:
            raise ValueError("File contains binary data.")
        return json.dumps({"text": data[:12000],
                           "next_offset": offset + 12000 if len(data) > 12000 else None})
    except OSError:
        return json.dumps({"error": "Could not access the requested path."})
    except (TypeError, ValueError, RuntimeError) as exc:
        return json.dumps({"error": str(exc)})
