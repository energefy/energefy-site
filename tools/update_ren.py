#!/usr/bin/env python3
"""Descarrega do REN Data Hub o mix elétrico do dia, o preço MIBGAS e o armazenamento
subterrâneo de gás, e escreve data/ren.json (formato compacto, só o que o site usa).

Só usa a biblioteca padrão. Se uma das partes falhar, mantém o valor anterior dessa parte.
Para testar sem rede: REN_FIXTURES=pasta python3 tools/update_ren.py
(a pasta deve ter mix.json, gasprice.json e storage.json com as respostas da API).
"""
import gzip, http.client, json, os, sys, time, urllib.error, urllib.parse, urllib.request, datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = "https://servicebus.ren.pt/datahubapi"
OUT = Path(__file__).resolve().parent.parent / "data" / "ren.json"
FIX = os.environ.get("REN_FIXTURES")
LISBON = ZoneInfo("Europe/Lisbon")

KEEP = ["Consumo", "Consumo + Armazenamento", "Hídrica", "Eólica", "Solar", "Biomassa", "Ondas", "Gás Natural",
        "Carvão", "Outra Térmica", "Importação", "Exportação", "Bombagem", "Injeção de Baterias"]


class Missing(Exception):
    """A API respondeu 404 (ainda sem dados para esta data)."""


def log(*a):
    print(*a, file=sys.stderr)


def get(path, fixture, **params):
    if FIX:
        return json.loads((Path(FIX) / fixture).read_text(encoding="utf-8"))
    url = BASE + "/" + path + "?" + urllib.parse.urlencode(params)
    last = None
    for attempt in range(1, 4):                      # a ligação pode cair a meio: repete até 3 vezes
        req = urllib.request.Request(url, headers={
            "User-Agent": "energefy.com data refresh (+https://energefy.com)",
            "Accept": "application/json",
            "Accept-Encoding": "gzip"})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding", "").lower() == "gzip":
                    raw = gzip.decompress(raw)
            return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read()[:200].decode("utf-8", "replace")
            msg = f"HTTP {e.code} em {url} -> {body!r}"
            if e.code in (404, 204):
                raise Missing(msg)
            if e.code < 500 and e.code != 429:
                raise RuntimeError(msg)
            last = msg
        except (http.client.IncompleteRead, http.client.RemoteDisconnected, ConnectionError, TimeoutError, urllib.error.URLError) as e:
            last = f"{type(e).__name__}: {e}"
        log(f"info tentativa {attempt}/3 falhou: {last}")
        time.sleep(2 * attempt)
    raise RuntimeError(f"falhou após 3 tentativas: {url} -> {last}")


def rnd(v, n=1):
    return None if v is None else round(float(v), n)


def has_values(arr):
    return any(v is not None for v in (arr or []))


def fetch_mix(today):
    for off in (0, 1, 2):                            # hoje; se ainda não houver dados, ontem, anteontem
        d = today - dt.timedelta(days=off)
        try:
            j = get("electricity/ElectricityProductionBreakdownDaily", "mix.json", culture="pt-PT", date=d.isoformat())
        except Missing as e:
            log("info mix", d, e)
            continue
        series = {s["name"]: s.get("data") for s in j.get("series", [])}
        if has_values(series.get("Consumo")):
            log("info mix: a usar", d)
            return {"date": d.isoformat(),
                    "unit": "MW",
                    "series": {k: [rnd(v) for v in series[k]] for k in KEEP if k in series}}
    raise RuntimeError("sem dados nos últimos 3 dias")


def fetch_gas_prices(today):
    for months_back in (0, 1):                       # mês atual; se vazio (início de mês), o anterior
        y, m = today.year, today.month - months_back
        if m < 1:
            y, m = y - 1, 12
        try:
            j = get("gas/GasMarketPricesDaily", "gasprice.json", culture="pt-PT", year=y, month=m)
        except Missing as e:
            log("info gás", y, m, e)
            continue
        s = {x["name"]: x.get("data") for x in j.get("series", [])}
        days = len(j["xAxis"]["categories"])
        pt, es = s.get("PT") or [], s.get("ES") or []
        if has_values(pt) or has_values(es):
            return {"month": f"{y}-{m:02d}", "days": days,
                    "pt": [rnd(v, 2) for v in pt], "es": [rnd(v, 2) for v in es], "unit": "€/MWh"}
    raise RuntimeError("gás: sem preços neste mês nem no anterior")


def fetch_storage(today):
    for off in range(0, 6):                          # o valor de hoje pode ainda não existir
        d = today - dt.timedelta(days=off)
        try:
            j = get("gas/GasUndergroundStorageBalanceDaily", "storage.json", culture="pt-PT", date=d.isoformat())
        except Missing as e:
            log("info armazenamento", d, e)
            continue
        ex = (j.get("Existências") or {})
        stock = (ex.get("data") or {}).get("daily_Accumulation")
        pct = next((x.get("daily_Accumulation") for x in ex.get("additionalDetails", []) if x.get("type") == "PERCENTAGEM"), None)
        if stock:
            log("info armazenamento: a usar", d)
            return {"date": d.isoformat(), "stock": rnd(stock, 0), "pct": rnd(pct, 1),
                    "in": rnd((j.get("Entradas") or {}).get("total"), 0),
                    "out": rnd((j.get("Saídas") or {}).get("total"), 0)}
    raise RuntimeError("sem dados nos últimos 6 dias")


def main():
    old = {}
    if OUT.exists():
        try:
            old = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:
            pass
    today = dt.datetime.now(LISBON).date()
    new, errors = dict(old), []
    try:
        new["mix"] = fetch_mix(today)
    except Exception as e:
        errors.append(f"mix: {e}")
    try:
        gas = fetch_gas_prices(today)
        try:
            gas["storage"] = fetch_storage(today)
        except Exception as e:
            errors.append(f"armazenamento: {e}")
            gas["storage"] = (old.get("gas") or {}).get("storage")
        new["gas"] = gas
    except Exception as e:
        errors.append(f"gás: {e}")

    for e in errors:
        print("AVISO", e, file=sys.stderr)
    if not new.get("mix") and not new.get("gas"):
        sys.exit("Nenhum dado da REN obtido.")
    new["updated"] = dt.datetime.now(LISBON).strftime("%Y-%m-%d %H:%M")
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(new, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print("ren.json escrito:", ", ".join(k for k in ("mix", "gas") if new.get(k)))
    if errors:
        sys.exit(1)                                   # deixa a tarefa vermelha para se notar, mas os dados bons ficam gravados


main()
