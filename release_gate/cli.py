"""Command-line entry point: release-gate {generate, check, db-init, eval}.

Heavy modules are imported inside the command functions so that `--help` and the
db commands work even while other modules are still being built.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Optional, Sequence


def _cmd_generate(args: argparse.Namespace) -> int:
    from release_gate.generator.cabinet import generate_job
    from release_gate.generator.writers import write_job
    from release_gate.library import load_library

    library = load_library()
    os.makedirs(args.out, exist_ok=True)
    for i in range(args.n):
        job_id = f"J{i + 1:03d}"
        seed = args.seed + i
        pkg = generate_job(job_id, seed, library)
        write_job(pkg, os.path.join(args.out, job_id))
        print(f"generated {job_id} (seed {seed}) -> {os.path.join(args.out, job_id)}")
    return 0


def _print_table(result) -> None:
    status = "PASS" if result.passed else "FAIL"
    print(
        f"{status}  job {result.job_id}  mode={result.mode}  "
        f"rules={len(result.rules_run)}  findings={len(result.findings)}"
    )
    if not result.findings:
        return
    header = ("SEV", "PART", "RULE", "MESSAGE", "EXPECTED", "ACTUAL")
    rows = [
        (
            f.severity,
            f.part_id or "-",
            f"{f.rule_id} {f.rule_name}",
            f.message,
            f.expected if f.expected is not None else "-",
            f.actual if f.actual is not None else "-",
        )
        for f in result.findings
    ]
    widths = [max(len(str(r[i])) for r in [header, *rows]) for i in range(len(header))]
    for row in [header, *rows]:
        print("  ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(row)).rstrip())


def _cmd_check(args: argparse.Namespace) -> int:
    from release_gate.adapters import load_job
    from release_gate.config import load_config
    from release_gate.library import load_library
    from release_gate.rules.engine import run_checks

    try:
        pkg = load_job(args.job_dir)
    except (FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    result = run_checks(pkg, load_library(), load_config(), mode=args.mode)

    run_id: Optional[int] = None
    if args.db:
        from release_gate.db import store

        conn = store.connect()
        try:
            store.init_schema(conn)
            run_id = store.record_run(conn, os.path.abspath(args.job_dir), pkg, result)
        finally:
            conn.close()

    if args.json:
        data = result.model_dump()
        if run_id is not None:
            data["run_id"] = run_id
        print(json.dumps(data, indent=2))
    else:
        _print_table(result)
        if run_id is not None:
            print(f"recorded run id: {run_id}")
    return 0 if result.passed else 1


def _cmd_db_init(args: argparse.Namespace) -> int:
    from release_gate.db import store

    conn = store.connect()
    try:
        store.init_schema(conn)
    finally:
        conn.close()
    print("schema ready")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="release-gate", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command")

    gen = sub.add_parser("generate", help="generate synthetic job folders")
    gen.add_argument("--out", required=True, help="output directory (job folders go inside)")
    gen.add_argument("--n", type=int, default=1, help="number of jobs (ids J001..)")
    gen.add_argument("--seed", type=int, default=0, help="base seed; job i uses seed+i")
    gen.set_defaults(func=_cmd_generate)

    chk = sub.add_parser("check", help="check one job folder")
    chk.add_argument("job_dir")
    chk.add_argument("--mode", choices=["cross", "single"], default="cross")
    chk.add_argument("--db", action="store_true", help="record the run in Postgres")
    chk.add_argument("--json", action="store_true", help="print the result as JSON")
    chk.set_defaults(func=_cmd_check)

    dbi = sub.add_parser("db-init", help="create or update the database schema")
    dbi.set_defaults(func=_cmd_db_init)

    # Handled before argparse in main(); listed here so it shows in --help.
    sub.add_parser("eval", help="evaluation harness (release_gate.eval.run_eval)")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list[:1] == ["eval"]:
        from release_gate.eval.run_eval import main as eval_main

        return int(eval_main(args_list[1:]) or 0)

    parser = build_parser()
    args = parser.parse_args(args_list)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
