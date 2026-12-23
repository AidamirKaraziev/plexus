#!/usr/bin/env python3
import argparse
import json


MODELS_BY_TASK = {
    "architecture": "gpt-6.3-astra",
    "accounting": "gpt-6.3-astra",
    "delphi": "gpt-6.3-astra",
    "orchestration": "gpt-6.3-astra",
    "go": "gpt-6.2-sol",
    "react": "gpt-6.2-sol",
    "tests": "gpt-6.2-sol",
    "directories": "gpt-6.2-sol",
    "knowledge": "gpt-6.1-terra",
    "canvas": "gpt-6.1-terra",
    "search": "gpt-6.1-terra",
    "bulk": "gpt-6.1-terra",
    "ui": "gpt-6.1-terra",
}


def main():
    parser = argparse.ArgumentParser(description="Подобрать модель для типа задачи.")
    parser.add_argument("task", choices=MODELS_BY_TASK)
    parser.add_argument("--available", nargs="*", metavar="ID")
    args = parser.parse_args()

    model = MODELS_BY_TASK[args.task]
    if args.available is not None and model not in args.available:
        parser.error(f"Для задачи {args.task} нужна модель {model}, которой нет в списке доступных.")

    print(json.dumps({"model": model, "reasoning_effort": "low", "fork_turns": "none"}))


if __name__ == "__main__":
    main()
