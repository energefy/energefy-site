#!/usr/bin/env python3
"""Descarrega do REN Data Hub o mix elétrico do dia, o preço MIBGAS e o armazenamento
subterrâneo de gás, e escreve data/ren.json (formato compacto, só o que o site usa).

Só usa a biblioteca padrão (e o curl, se existir, como segundo método de download).
Para o mix e o armazenamento: 3 tentativas para hoje e, se não resultar, 3 tentativas para ontem.
Se uma das partes falhar, mantém o valor anterior dessa parte.
Para testar sem rede: REN_FIXTURES=pasta python3 tools/update_ren.py
(a pasta deve ter mix.json, gasprice.json e storage.json com as respostas da API).
"""
import gzip, http.client, json, os, shutil, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = "https://servicebus.ren.pt/datahubapi"
OUT = Path(__file__).resolve().parent.parent / "data" / "ren.json"
FIX = os.environ.get("REN_FIXTURES")
LISBON = ZoneInfo("Europe/Lisbon")
UA = "energefy.com data refresh (+https://energefy.com)"
TRIES, WAIT = 3, 3

KEEP = ["Consumo", "Consumo + Armazenamento", "Hídrica", "Eólica", "Solar", "Biomassa", "Ondas", "Gás Natural",
        "Carvão", "Outra Térmica", "Importação", "Exportação", "Bombagem", "Injeção de Baterias"]


class Missing(Exception):
    """A API respondeu 404/204: ainda sem dados para esta data."""


class Transient(Exception):
    """Falha de ligação ou de servidor: vale a pena tentar de novo."""


def log(*a):
    print(*a, file=sys.stderr)


def _urllib_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json", "Accept-Encoding": "gzip"})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            raw = r.read()
            if r.headers.get("Content-Encoding", "").lower() == "gzip":
                raw = gzip.decompress(raw)
        return json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read()[:200].decode("utf-8", "replace")
        msg = f"HTTP {e.code} -> {body!r}"
        if e.code in (404, 204):
            raise Missing(msg)
        raise (Transient(msg) if e.code >= 500 or e.code == 429 else RuntimeError(msg))
    except (http.client.HTTPException, ConnectionError, TimeoutError, urllib.error.URLError, OSError) as e:
        raise Transient(f"{type(e).__name__}: {e}")


def _curl_get(url):
    """Segundo método: o curl negoceia a ligação de outra forma (por exemplo HTTP/2)."""
    if not shutil.which("curl"):
        raise Transient("curl indisponível")
    p = subprocess.run(["curl", "-sS", "--compressed", "-m", "25", "-A", UA, "-H", "Accept: application/json",
                        "-w", "\n%{http_code} %{http_version} %{size_download}", url], capture_output=True)
    body, _, meta = p.stdout.rpartition(b"\n")
    code, ver, size = (meta.decode().split() + ["?", "?", "?"])[:3]
    log(f"info curl: HTTP {code}, versão {ver}, {size} bytes, saída {p.returncode} {p.stderr.decode()[:120].strip()}")
    if code in ("404", "204"):
        raise Missing(f"HTTP {code} -> {body[:200]!r}")
    if p.returncode != 0 or not code.startswith("2"):
        raise Transient(f"curl falhou (HTTP {code})")
    return json.loads(body.decode("utf-8"))


def get(path, fixture, **params):
    """Um único pedido. Se o urllib perder a ligação a meio, tenta o curl nesse mesmo pedido."""
    if FIX:
        return json.loads((Path(FIX) / fixture).read_text(encoding="utf-8"))
    url = BASE + "/" + path + "?" + urllib.parse.urlencode(params)
    try:
        return _urllib_get(url)
    except Transient as e:
        log(f"info python falhou ({e}); a tentar com curl: {url}")
        try:
            return _curl_get(url)
        except Transient as e2:
            raise Transient(f"{e}; curl: {e2}")


def first_available(label, candidates, fn):
    """Para cada candidato (hoje, depois ontem): até TRIES tentativas. Devolve (candidato, resultado)."""
    for c in candidates:
        for t in range(1, TRIES + 1):
            try:
                return c, fn(c)
            except (Missing, Transient) as e:
                log(f"info {label} {c} tentativa {t}/{TRIES}: {e}")
                if t < TRIES:
                    time.sleep(WAIT)
    raise RuntimeError(f"{label}: sem dados em " + ", ".join(str(c) for c in candidates))


def rnd(v, n=1):
    return None if v is None else round(float(v), n)


def has_values(arr):
    return any(v is not None for v in (arr or []))


def fetch_mix(today):
    def one(d):
        j = get("electricity/ElectricityProductionBreakdownDaily", "mix.json", culture="pt-PT", date=d.isoformat())
        series = {s["name"]: s.get("data") for s in j.get("series", [])}
        if not has_values(series.get("Consumo")):
            raise Missing("resposta sem valores")
        return {"date": d.isoformat(), "unit": "MW",
                "series": {k: [rnd(v) for v in series[k]] for k in KEEP if k in series}}
    d, res = first_available("mix", [today, today - dt.timedelta(days=1)], one)
    log("info mix: a usar", d)
    return res


def fetch_storage(today):
    def one(d):
        j = get("gas/GasUndergroundStorageBalanceDaily", "storage.json", culture="pt-PT", date=d.isoformat())
        ex = j.get("Existências") or {}
        stock = (ex.get("data") or {}).get("daily_Accumulation")
        if not stock:
            raise Missing("resposta sem existências")
        pct = next((x.get("daily_Accumulation") for x in ex.get("additionalDetails", []) if x.get("type") == "PERCENTAGEM"), None)
        return {"date": d.isoformat(), "stock": rnd(stock, 0), "pct": rnd(pct, 1),
                "in": rnd((j.get("Entradas") or {}).get("total"), 0), "out": rnd((j.get("Saídas") or {}).get("total"), 0)}
    d, res = first_available("armazenamento", [today, today - dt.timedelta(days=1)], one)
    log("info armazenamento: a usar", d)
    return res


def fetch_gas_prices(today):
    prev = (today.replace(day=1) - dt.timedelta(days=1))
    def one(ym):
        y, m = ym
        j = get("gas/GasMarketPricesDaily", "gasprice.json", culture="pt-PT", year=y, month=m)
        s = {x["name"]: x.get("data") for x in j.get("series", [])}
        pt, es = s.get("PT") or [], s.get("ES") or []
        if not (has_values(pt) or has_values(es)):
            raise Missing("sem preços neste mês")
        return {"month": f"{y}-{m:02d}", "days": len(j["xAxis"]["categories"]),
                "pt": [rnd(v, 2) for v in pt], "es": [rnd(v, 2) for v in es], "unit": "€/MWh"}
    ym, res = first_available("gás", [(today.year, today.month), (prev.year, prev.month)], one)
    return res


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
        log("AVISO", e)
        print(f"::warning title=REN::{e}")      # aparece como aviso amarelo no GitHub, sem falhar a tarefa
    if not new.get("mix") and not new.get("gas"):
        sys.exit("Nenhum dado da REN obtido.")
    new["updated"] = dt.datetime.now(LISBON).strftime("%Y-%m-%d %H:%M")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(new, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print("ren.json escrito:", ", ".join(k for k in ("mix", "gas") if new.get(k)))
    # Se alguma parte falhou, os dados bons ficam gravados e a tarefa termina com aviso (não com erro),
    # para não gerar um email de falha a cada hora. Só falha se não houver dado nenhum.


main()
