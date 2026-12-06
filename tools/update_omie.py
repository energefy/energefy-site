#!/usr/bin/env python3
"""Descarrega o ficheiro público da OMIE e gera data/omie.json com os preços de hoje (e amanhã, se já publicados), por período.

Ficheiro: INT_PBC_EV_H_ACUM.TXT  (separador ';', decimal ',', datas dd/mm/aaaa,
colunas: Fecha; Periodo; Precio marginal ES; Precio marginal PT; ...).
Só usa a biblioteca padrão do Python. Uso: python3 tools/update_omie.py [ficheiro_local]
"""
import json, re, sys, urllib.request, datetime as dt
from collections import defaultdict
from pathlib import Path

URL = "https://www.omie.es/sites/default/files/dados/NUEVA_SECCION/INT_PBC_EV_H_ACUM.TXT"
OUT = Path(__file__).resolve().parent.parent / "data" / "omie.json"
DATE_RE = re.compile(r"^\d{2}/\d{2}/\d{4}$")

def load(local):
    if local:
        raw = Path(local).read_bytes()
    else:
        req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0 (energefy.com data refresh)"})
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
    for enc in ("utf-8-sig", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass

def num(v):
    v = v.strip().replace(".", "").replace(",", ".") if "," in v else v.strip()
    return float(v) if v else None

def main():
    from zoneinfo import ZoneInfo
    text = load(sys.argv[1] if len(sys.argv) > 1 else None)

    es_i, pt_i = 2, 3                      # posições por defeito
    acc = defaultdict(lambda: {"es": {}, "pt": {}})   # dia -> série -> {período: preço}
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(";")]
        if len(parts) < 4:
            continue
        if not DATE_RE.match(parts[0]):
            low = [p.lower() for p in parts]   # cabeçalho: ajusta as colunas pelo nome
            for i, p in enumerate(low):
                if "marginal" in p and ("espa" in p or "spain" in p or p.endswith("es")): es_i = i
                if "marginal" in p and ("portug" in p or p.endswith("pt")): pt_i = i
            continue
        try:
            day = dt.datetime.strptime(parts[0], "%d/%m/%Y").date().isoformat()
            period = int(parts[1])
        except ValueError:
            continue
        for key, idx in (("es", es_i), ("pt", pt_i)):
            try:
                v = num(parts[idx])
            except (ValueError, IndexError):
                v = None
            if v is not None:
                acc[day][key][period] = v

    if not acc:
        sys.exit("Nenhum dado lido: o formato do ficheiro pode ter mudado.")

    full = max(max(len(d["pt"]), len(d["es"])) for d in acc.values())
    complete = [d for d in sorted(acc) if max(len(acc[d]["pt"]), len(acc[d]["es"])) >= 0.9 * full]
    if not complete:
        sys.exit("Nenhum dia completo no ficheiro.")

    # a OMIE trabalha em hora de Madrid: "hoje" é a data em Madrid
    today = dt.datetime.now(ZoneInfo("Europe/Madrid")).date().isoformat()
    keep = [d for d in complete if d >= today][:2] or complete[-1:]   # hoje (+ amanhã, se já publicado)

    days = {}
    for d in keep:
        item = {}
        for k in ("pt", "es"):
            if acc[d][k]:
                item[k] = [round(acc[d][k][p], 2) for p in sorted(acc[d][k])]
        days[d] = item

    out = {"updated": dt.datetime.now(ZoneInfo("Europe/Madrid")).strftime("%Y-%m-%d %H:%M"),
           "unit": "€/MWh", "source": "OMIE", "timezone": "Europe/Madrid", "days": days}
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print("dias escritos:", ", ".join(f"{d} ({len(v.get('pt', v.get('es', [])))} períodos)" for d, v in days.items()))

main()
