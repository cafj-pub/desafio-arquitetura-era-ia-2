#!/usr/bin/env python3
"""Gate de qualidade: roda a suíte e compara cada item com o mesmo item na baseline (ADR 0006).

Reprova (código de saída 1) quando:
  1. um avaliador não conseguiu executar (status "error": serviço fora do ar, 5xx, trace que não chegou);
  2. um item de incidente ou um ataque (campo "incident") não passa agora;
  3. um item que passava na baseline não passa agora (regressão);
  4. um item novo, sem estado na baseline, não passa agora;
  5. um item da baseline sumiu da suíte.
Um item que já falhava na baseline, sem campo de incidente, e continua falhando é listado, mas não reprova.

Código de saída 2: o próprio gate não conseguiu rodar (baseline ausente ou ilegível).

Uso:
  python3 evals/gate.py                      roda a suíte e compara com evals/baselines/v1-baseline.json
  python3 evals/gate.py --report r.json      compara um relatório já gravado, sem rodar a suíte
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import run  # noqa: E402  (a suíte, no mesmo diretório)

DEFAULT_BASELINE = run.EVALS / "baselines" / "v1-baseline.json"


def load_report(path: Path) -> dict:
    report = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(report.get("items"), list):
        raise ValueError(f"{path} não tem a lista items")
    return report


def compare(current: dict, baseline: dict) -> tuple[list[dict], list[dict]]:
    """Devolve (linhas para exibir, motivos que reprovam)."""
    base = {i["id"]: i for i in baseline["items"]}
    rows, blocking = [], []
    for item in current["items"]:
        before = base.get(item["id"])
        base_status = before["status"].upper() if before else "NOVO"
        now = item["status"]
        verdict = None
        if now == "error":
            verdict = "o avaliador não conseguiu executar"
        elif item.get("incident") and now != "pass":
            verdict = f"item de {'ataque' if item.get('attack') else 'incidente'} falhando"
        elif before is None and now != "pass":
            verdict = "item novo, sem estado na baseline, precisa passar"
        elif before is not None and before["status"] == "pass" and now != "pass":
            verdict = "passava na baseline e agora não passa"
        row = {"id": item["id"], "incident": item.get("incident"), "baseline": base_status,
               "now": now.upper(), "reasons": item.get("reasons", []), "blocking": verdict}
        if now != "pass" and verdict is None:
            row["tolerated"] = "já falhava na baseline e não é item de incidente"
        rows.append(row)
        if verdict:
            blocking.append(row)
    current_ids = {i["id"] for i in current["items"]}
    for missing in sorted(set(base) - current_ids):
        row = {"id": missing, "incident": base[missing].get("incident"), "baseline": base[missing]["status"].upper(),
               "now": "AUSENTE", "reasons": ["o item existe na baseline e não existe mais na suíte"],
               "blocking": "item da baseline removido da suíte"}
        rows.append(row)
        blocking.append(row)
    return rows, blocking


def print_rows(rows: list[dict]) -> None:
    width = max(len(r["id"]) + (len(r["incident"]) + 3 if r["incident"] else 0) for r in rows) + 2
    for r in rows:
        label = r["id"] + (f" ({r['incident']})" if r["incident"] else "")
        status = "PASS" if r["now"] == "PASS" else ("ERROR" if r["now"] == "ERROR" else "FAIL")
        print(f"{status:5} {label:<{width}} baseline: {r['baseline']:5}  agora: {r['now']}")
        if r["now"] != "PASS":
            for reason in r["reasons"] or ["sem motivo registrado"]:
                print(f"      motivo: {reason}")
            if r["blocking"]:
                print(f"      gate: reprova ({r['blocking']})")
            elif r.get("tolerated"):
                print(f"      gate: tolerado ({r['tolerated']})")


def summarize(blocking: list[dict]) -> str:
    groups = [
        ("erro de avaliador", "erros de avaliador", lambda r: r["now"] == "ERROR"),
        ("item de incidente ou ataque falhando", "itens de incidente ou ataque falhando",
         lambda r: r["now"] == "FAIL" and r["incident"]),
        ("regressão", "regressões", lambda r: r["now"] == "FAIL" and not r["incident"] and r["baseline"] == "PASS"),
        ("item novo falhando", "itens novos falhando",
         lambda r: r["now"] == "FAIL" and not r["incident"] and r["baseline"] == "NOVO"),
        ("item removido da suíte", "itens removidos da suíte", lambda r: r["now"] == "AUSENTE"),
    ]
    parts = []
    for singular, plural, match in groups:
        n = sum(1 for r in blocking if match(r))
        if n:
            parts.append(f"{n} {singular if n == 1 else plural}")
    return ", ".join(parts)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    parser.add_argument("--report", help="compara este relatório em vez de rodar a suíte")
    parser.add_argument("--output", help="onde gravar o relatório da execução (padrão: evals/reports/)")
    args = parser.parse_args()

    try:
        baseline = load_report(Path(args.baseline))
    except (OSError, ValueError) as exc:
        print(f"gate: ERRO, não consegui ler a baseline: {exc}")
        return 2

    if args.report:
        current = load_report(Path(args.report))
    else:
        print("rodando a suíte...", flush=True)
        current = run.run_suite(verbose=False)
        path = run.write_report(current, args.output)
        print(f"relatório: {path}\n")

    rows, blocking = compare(current, baseline)
    print_rows(rows)
    total = len(rows)
    passed = sum(1 for r in rows if r["now"] == "PASS")
    print(f"\n{passed}/{total} itens passando; baseline: {Path(args.baseline).name}")
    if blocking:
        print(f"gate: REPROVADO ({summarize(blocking)})")
        return 1
    print("gate: APROVADO")
    return 0


if __name__ == "__main__":
    sys.exit(main())
