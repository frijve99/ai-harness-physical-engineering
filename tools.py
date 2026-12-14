"""Read tools for a directory containing the current task's supplied inputs."""

import json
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
           {"path": {"type": "string"}, "offset": {"type": "integer", "minimum": 0}}, ["path"]),
]


def top_level_file(root: Path, path: Path) -> bool:
    return (path.parent == root and not path.name.startswith(".")
            and path.resolve() == path and path.is_file())


def run_tool(root: Path, name: str, arguments: str, *, top_level_only: bool = False) -> str:
    try:
        args = json.loads(arguments)
        if not isinstance(args, dict) or name not in {"list_files", "read_text"}:
            raise ValueError("Invalid tool call.")
        path = Path(args.get("path", "."))
        if path.anchor or ":" in str(path) or path.is_reserved():
            raise ValueError("Use a relative input path.")
        if top_level_only:
            if name == "list_files" and path == Path("."):
                return json.dumps(sorted(p.name for p in root.iterdir() if top_level_file(root, p)))
            if name != "read_text" or not top_level_file(root, root / path):
                raise ValueError("Choose a visible file in the current folder or start with --input-dir.")
        target = (root / path).resolve()
        if not target.is_relative_to(root):
            raise ValueError("Path outside the input directory.")
        if name == "list_files":
            entries = sorted(p.name + ("/" if p.is_dir() else "") for p in target.iterdir()
                             if p.resolve().is_relative_to(root))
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
        return json.dumps({"error": "Could not open the requested input path."})
    except (TypeError, ValueError, RuntimeError) as exc:
        return json.dumps({"error": str(exc)})
