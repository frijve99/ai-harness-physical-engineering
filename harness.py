"""Interactive engineering assistant and one-shot command line client."""

import argparse
import sys
from pathlib import Path

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.text import Text
from rich.table import Table

import agents


COMMANDS = {
    "/usage": "Show session token usage and cached input",
    "/model": "Choose a model, or use /model ID",
    "/clear": "Start a fresh conversation",
    "/help": "List commands",
    "/exit": "Quit the harness",
}


class CommandCompleter(Completer):
    def get_completions(self, document, complete_event):
        prefix = document.text_before_cursor.lower()
        if not prefix.startswith("/") or document.text_after_cursor:
            return
        for command, description in COMMANDS.items():
            if command.startswith(prefix):
                yield Completion(command, start_position=-len(prefix), display_meta=description)


def show_usage(console, responses):
    if not responses:
        console.print("No model responses yet this session.")
        return
    table = Table(title=f"Session usage ({len(responses)} model responses)")
    table.add_column("Tokens")
    table.add_column("Reported sum", justify="right")
    table.add_column("Responses reporting", justify="right")
    for label, key in (("Input", "prompt_tokens"), ("Cached input", "cached_tokens"),
                       ("Output", "completion_tokens"), ("Total", "total_tokens")):
        values = []
        for usage in responses:
            if isinstance(usage, dict):
                fields = usage.get("prompt_tokens_details") if key == "cached_tokens" else usage
                value = fields.get(key) if isinstance(fields, dict) else None
                if type(value) is int and value >= 0:
                    values.append(value)
        table.add_row(label, f"{sum(values):,}" if values else "Unreported",
                      f"{len(values)}/{len(responses)}")
    console.print(table)


def answer_question(question: str, input_dir: Path | None = None) -> int:
    try:
        print(agents.ask(question, input_dir))
    except (ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


def confirm_write(console: Console, target: Path, content: str, before: str | None) -> bool:
    if not sys.stdin.isatty() or not console.is_terminal:
        return False
    display_path = "".join(c if c.isprintable() else ascii(c)[1:-1] for c in str(target))
    action = "Create" if before is None else "Update"
    details = Text(f"{action} file  {display_path}")
    start = 0
    if before is not None:
        # Center previews on the first change, even after a long shared prefix.
        shared = min(len(before), len(content))
        first = next((i for i in range(shared) if before[i] != content[i]), shared)
        start = max(0, first - 40)
    for label, value in (("Before", before), ("Proposed", content)):
        if value is not None:
            excerpt = repr(value[start:start + 240])
            details.append(f"\n{label}  " + ("..." if start else "") + excerpt
                           + ("..." if len(value) > start + 240 else ""))
    console.print(Panel(details, title="File permission", border_style="yellow"))
    try:
        return console.input(f"{action} this file? \\[y/N] ").strip().lower() in {"y", "yes"}
    except (KeyboardInterrupt, EOFError):
        return False


def chat(input_dir: Path | None) -> int:
    console = Console(highlight=False)
    root = (input_dir or Path.cwd()).resolve()
    output_dir = agents.new_output_dir()
    scope = "folder and subfolders" if input_dir else "top-level files"
    workspace = Text("Workspace  ", style="dim")
    workspace.append(str(root), style="bold")
    workspace.append(f"\nRead access  {scope}", style="dim")
    workspace.append(f"\nOutputs  {output_dir}", style="dim")
    console.print(Panel.fit(workspace, title="AI Harness", border_style="cyan"))
    console.print("Type a message or / for commands.", style="dim")
    prompt = None
    if sys.stdin.isatty() and console.is_terminal:
        prompt = PromptSession(completer=CommandCompleter(), complete_while_typing=True,
                               reserve_space_for_menu=len(COMMANDS))
    history = []
    usage_reports = []
    session_model = None

    def trace(event: str, detail: str) -> None:
        line = Text("  " if event == "result" else "  > ", style="cyan")
        line.append(detail, style="dim" if event == "result" else "bold cyan")
        console.print(line)

    while True:
        try:
            console.print()
            console.rule(style="dim", characters="─" if prompt else "-")
            line = prompt.prompt([("bold ansicyan", "> ")]) if prompt else console.input("[bold cyan]> [/]")
            question = line.strip()
            if not question:
                continue
            command = question.lower()
            if command == "/exit":
                return 0
            if command in ("/", "/help"):
                for name, description in COMMANDS.items():
                    console.print(Text(f"{name:<8} {description}"))
                continue
            if command == "/usage":
                show_usage(console, usage_reports)
                continue
            if command.split()[0] == "/model":
                parts = question.split(maxsplit=1)
                if len(parts) == 2:
                    session_model = parts[1]
                else:
                    default, models = agents.list_models()
                    console.print(Text(f"Current model  {session_model or default}"))
                    if not models:
                        console.print("Provider listed no models. Use /model ID to select directly.")
                        continue
                    for number, model_id in enumerate(models, 1):
                        console.print(Text(f"{number:>3}  {model_id}"))
                    selection = console.input("Model number (Enter to keep current): ").strip()
                    if not selection:
                        continue
                    if not selection.isdecimal() or not 1 <= int(selection) <= len(models):
                        raise ValueError("Choose a number from the model list.")
                    session_model = models[int(selection) - 1]
                console.print(Text(f"Session model  {session_model}"))
                continue
            if command == "/clear":
                history.clear()
                console.print("Conversation cleared.", style="dim")
                continue
            with console.status("Working...", spinner="line", spinner_style="cyan") as status:
                def approve_write(target, content, before):
                    status.stop()
                    try:
                        return confirm_write(console, target, content, before)
                    finally:
                        status.start()

                answer = agents.ask(question, input_dir, history=history, trace=trace,
                                    output_dir=output_dir, approve_write=approve_write,
                                    on_usage=usage_reports.append, model=session_model)
            history.extend([{"role": "user", "content": question},
                            {"role": "assistant", "content": answer}])
            console.print()
            console.print("Assistant", style="bold cyan")
            console.print(Markdown(answer))
        except EOFError:
            return 0
        except KeyboardInterrupt:
            console.print("\nInterrupted. Use /exit to quit.", style="dim")
        except (ValueError, RuntimeError) as exc:
            console.print(Text(f"Error: {exc}", style="red"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", nargs="?", help="Engineering question to send to the model")
    parser.add_argument("--input-dir", type=Path, help="Folder containing only the supplied task inputs")
    args = parser.parse_args()
    if args.question is not None:
        return answer_question(args.question, args.input_dir)
    return chat(args.input_dir)


if __name__ == "__main__":
    raise SystemExit(main())
