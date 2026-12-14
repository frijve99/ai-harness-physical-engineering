"""Ask engineering questions interactively or pass one question on the command line."""

import argparse
import sys

import agents


def answer_question(question: str) -> int:
    try:
        answer = agents.ask(question)
    except (ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(answer)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", nargs="?", help="Engineering question to send to the model")
    args = parser.parse_args()
    if args.question is not None:
        return answer_question(args.question)

    print("Ask a question, or type /exit to quit.")
    try:
        while True:
            question = input("You> ").strip()
            if question.lower() == "/exit":
                return 0
            if question:
                answer_question(question)
    except (EOFError, KeyboardInterrupt):
        print()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
