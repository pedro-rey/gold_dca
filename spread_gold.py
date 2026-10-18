import requests
import pandas as pd
import re
import os
import csv
from bs4 import BeautifulSoup
from datetime import datetime
from typing import Optional, List, Dict, Tuple

try:
    import yfinance as yf
except Exception:
    yf = None

# Parser genérico compartido con el monitor (JSON-LD, fichas de producto, tarjetas WooCommerce).
# Se usa para las tiendas sin parser específico (Degussa, CIODE). Mismas reglas que el monitor.
try:
    from gold_dca_monitor import CONFIG as MONITOR_CONFIG, GoldDCAMonitorV2
except Exception as _e:
    MONITOR_CONFIG, GoldDCAMonitorV2 = None, None
    print(f"[WARN] Parser genérico no disponible (gold_dca_monitor.py no importable: {_e})")


CSV_DIR = "csv"
SESSION = requests.Session()

SITES = [
    {"site": "Andorrano", "url": "https://www.andorrano-joyeria.com/precio-del-oro"},
    {"site": "Tu Oro Vale Más", "url": "https://www.tuorovalemas.com/lingotes-de-oro/"},
    {"site": "Degussa", "url": "https://shop.degussa-mp.es/oro/barras-oro"},
    {"site": "CIODE", "url": "https://ciode.es/categoria-producto/lingotes-de-oro/"},
]

GENERIC_BUYBACK_SOURCES = {
    "generic_1oz_gold",
    "generic_gold",
    "gram_price",
    "compro_oro",
    "generic_buyback",
}

# Mismo mínimo que el monitor (las monedas baratas cotizan algo por debajo de GC=F, que es un futuro)
MIN_RETAIL_PREMIUM_PCT = (MONITOR_CONFIG or {}).get("prima_minima_retail_pct", 1.0) if MONITOR_CONFIG else 1.0
MAX_REASONABLE_PREMIUM_PCT = 18.0
MAX_VALID_SPREAD_PCT = 15.0


def ensure_csv_dir() -> None:
    os.makedirs(CSV_DIR, exist_ok=True)


def timestamp_tag() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def fetch_html(url: str) -> Optional[str]:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Referer": "https://www.google.com/",
        "Connection": "keep-alive",
    }

    try:
        response = SESSION.get(url, headers=headers, timeout=20)
        response.raise_for_status()
        return response.text
    except Exception as e:
        print(f"[ERROR] No se pudo leer {url}: {e}")
        return None


def get_reference_gold_eur() -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """Referencia aproximada: GC=F USD/oz convertido a EUR/oz."""
    if yf is None:
        return None, None, None

    try:
        gold = yf.Ticker("GC=F").history(period="5d", interval="1d")
        eurusd = yf.Ticker("EURUSD=X").history(period="5d", interval="1d")

        if gold.empty or eurusd.empty:
            return None, None, None

        gold_usd = float(gold["Close"].dropna().iloc[-1])
        eurusd_rate = float(eurusd["Close"].dropna().iloc[-1])
        gold_eur = gold_usd / eurusd_rate if eurusd_rate else None
        return gold_eur, gold_usd, eurusd_rate

    except Exception as e:
        print(f"[WARN] No se pudo obtener referencia GC=F/EURUSD: {e}")
        return None, None, None


def parse_price(text: str) -> Optional[float]:
    if not text:
        return None

    matches = re.findall(
        r"(\d{1,3}(?:\.\d{3})*,\d{2}|\d{3,6},\d{2})\s*€",
        text,
    )

    if not matches:
        return None

    raw = matches[0].replace(".", "").replace(",", ".")

    try:
        return float(raw)
    except Exception:
        return None


def classify_spread(spread_pct: Optional[float]) -> str:
    if spread_pct is None or pd.isna(spread_pct):
        return "SIN RECOMPRA"

    if spread_pct < 8:
        return "MUY INTERESANTE"

    if spread_pct < 10:
        return "INTERESANTE"

    if spread_pct < 12:
        return "NORMAL"

    return "CARO"


def detect_brand(product: str) -> Optional[str]:
    p = (product or "").upper()

    if "SEMPSA" in p:
        return "SEMPSA"
    if "VALCAMBI" in p:
        return "Valcambi"
    if "PAMP" in p:
        return "PAMP"
    if "ARGOR" in p:
        return "Argor-Heraeus"
    for nombre in ("KRUGERRAND", "MAPLE", "BRITANNIA", "FILARM", "CANGURO", "EAGLE", "BUFFALO"):
        if nombre in p:
            return nombre.title()

    return None


def detect_product_type(product: str) -> Optional[str]:
    p = (product or "").lower()

    if "1oz" in p or "1 oz" in p or "1 onza" in p:
        return "Lingote estándar 1 oz"
    if "10g" in p or "10 g" in p:
        return "Lingote 10g"
    if "20g" in p or "20 g" in p:
        return "Lingote 20g"
    if "50g" in p or "50 g" in p:
        return "Lingote 50g"
    if "100g" in p or "100 g" in p:
        return "Lingote 100g"

    return None


def sanitize_buyback(
        sell_price: Optional[float],
        buyback_price: Optional[float],
        buyback_source: Optional[str],
) -> Tuple[Optional[float], Optional[str], str]:
    if buyback_price is None:
        return None, None, "OK venta"

    if buyback_source in GENERIC_BUYBACK_SOURCES:
        return None, None, "OK venta; recompra genérica descartada"

    if sell_price:
        spread_pct = (sell_price - buyback_price) / sell_price * 100
        if spread_pct < 0:
            return None, None, "OK venta; recompra descartada por spread negativo"
        if spread_pct > MAX_VALID_SPREAD_PCT:
            return None, None, f"OK venta; recompra descartada por spread irreal ({spread_pct:.2f}%)"

    return buyback_price, buyback_source, "OK compra/recompra"


def build_row(
        site: str,
        brand: Optional[str],
        product: Optional[str],
        product_type: Optional[str],
        sell_price: Optional[float],
        buyback_price: Optional[float],
        url: str,
        confidence: str,
        warning: str,
        status: str,
        buyback_source: Optional[str] = None,
) -> Dict:
    buyback_price, buyback_source, clean_status = sanitize_buyback(
        sell_price=sell_price,
        buyback_price=buyback_price,
        buyback_source=buyback_source,
    )

    if status.startswith("OK"):
        status = clean_status

    spread_eur = None
    spread_pct = None

    if sell_price and buyback_price:
        spread_eur = round(sell_price - buyback_price, 2)
        spread_pct = round((spread_eur / sell_price) * 100, 2)

    return {
        "site": site,
        "brand": brand,
        "product": product,
        "product_type": product_type,
        "sell_price": round(sell_price, 2) if sell_price else None,
        "reference_gold_eur": None,
        "premium_pct": None,
        "buyback_price": round(buyback_price, 2) if buyback_price else None,
        "buyback_source": buyback_source,
        "spread_eur": spread_eur,
        "spread_pct": spread_pct,
        "alert": classify_spread(spread_pct),
        "ranking_eligible": True if sell_price else False,
        "diff_vs_best": None,
        "ranking_compra": None,
        "confidence": confidence,
        "warning": warning,
        "status": status,
        "url": url,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
    }


def scrape_andorrano(url: str) -> List[Dict]:
    html = fetch_html(url)

    if not html:
        return [
            build_row("Andorrano", None, None, None, None, None, url, "LOW", "Sin HTML", "No encontrado")
        ]

    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(" ", strip=True)

    rows = []

    # Nota: el precio "compramos" de Andorrano es la recompra genérica de oro 1 oz, no la del lingote
    # concreto, así que no sirve para calcular spread. Se omite en vez de capturarlo y descartarlo después.
    product_patterns = [
        r"(Lingote de Oro SEMPSA de 1oz.*?\d{1,3}(?:\.\d{3})*,\d{2}\s*€)",
        r"(Lingote de Oro Valcambi de 1oz.*?\d{1,3}(?:\.\d{3})*,\d{2}\s*€)",
    ]

    for pattern in product_patterns:
        match = re.search(pattern, text, re.IGNORECASE)

        if not match:
            continue

        product_text = re.sub(r"\s+", " ", match.group(1)).strip()
        sell_price = parse_price(product_text)

        clean_product = re.sub(
            r"\d{1,3}(?:\.\d{3})*,\d{2}\s*€",
            "",
            product_text,
        ).strip()

        brand = detect_brand(clean_product)

        rows.append(
            build_row(
                site="Andorrano",
                brand=brand,
                product=clean_product,
                product_type=detect_product_type(clean_product),
                sell_price=sell_price,
                buyback_price=None,
                url=url,
                confidence="MEDIUM",
                warning="Parser Andorrano: validar contra referencia; recompra genérica no usada",
                status="OK venta",
            )
        )

    if not rows:
        rows.append(
            build_row("Andorrano", None, None, None, None, None, url, "LOW", "Sin precio venta", "No encontrado")
        )

    return rows


def scrape_tu_oro_vale_mas(url: str) -> List[Dict]:
    html = fetch_html(url)

    if not html:
        return [
            build_row("Tu Oro Vale Más", None, None, None, None, None, url, "LOW", "403 o bloqueado", "No encontrado")
        ]

    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(" ", strip=True)

    rows = []

    pattern = (
        r"(Comprar ahora!\s*"
        r"\d{1,3}(?:\.\d{3})*,\d{2}\s*€\s*"
        r"Lingote de Oro SEMPSA\s*-\s*1 Onza)"
    )

    match = re.search(pattern, text, re.IGNORECASE)

    if match:
        product_text = re.sub(r"\s+", " ", match.group(1)).strip()
        sell_price = parse_price(product_text)

        rows.append(
            build_row(
                site="Tu Oro Vale Más",
                brand="SEMPSA",
                product=product_text,
                product_type="Lingote estándar 1 oz",
                sell_price=sell_price,
                buyback_price=None,
                url=url,
                confidence="HIGH",
                warning="OK",
                status="OK venta",
            )
        )

    if not rows:
        rows.append(
            build_row("Tu Oro Vale Más", None, None, None, None, None, url, "LOW", "Sin precio venta", "No encontrado")
        )

    return rows


def scrape_generic(site: str, url: str, reference_gold_eur: Optional[float] = None,
                   tienda: Optional[Dict] = None) -> List[Dict]:
    """Usa el scraper del monitor (monedas o lingotes 1 oz según CONFIG["producto"])."""
    if GoldDCAMonitorV2 is None:
        return [build_row(site, None, None, None, None, None, url, "LOW", "Sin parser específico", "Revisar manualmente")]

    cfg = dict(
        MONITOR_CONFIG,
        tiendas_oro=[tienda or {"site": site, "url": url}],
        physical_debug_file=None,  # no ensuciar el debug del monitor
    )
    scraper = GoldDCAMonitorV2.solo_calculo(cfg)
    try:
        ofertas = scraper.obtener_precios_oro_fisico(reference_gold_eur)
    except Exception as e:
        return [build_row(site, None, None, None, None, None, url, "LOW", f"Error parser genérico: {e}", "No encontrado")]

    rows = []
    for o in ofertas:
        if o.get("sell_price") is None:
            continue
        conf = o.get("physical_confidence") or "LOW"
        conf = "MEDIUM" if conf == "MEDIUM_PENDING" else conf
        rows.append(build_row(
            site=site,
            brand=o.get("brand"),
            product=o.get("product"),
            product_type=("Moneda 1 oz" if o.get("tipo") == "moneda" else "Lingote estándar 1 oz"),
            sell_price=o.get("sell_price"),
            buyback_price=o.get("buyback_price"),
            buyback_source=o.get("source_method"),
            url=o.get("url") or url,
            confidence=conf,
            warning=f"Parser genérico ({o.get('source_method')})",
            status="OK venta",
        ))

    if not rows:
        err = next((o.get("status") for o in ofertas if str(o.get("status", "")).startswith("ERROR")), None)
        rows.append(build_row(site, None, None, None, None, None, url, "LOW",
                              err or "Parser genérico sin producto 1 oz", "No encontrado"))
    return rows


def validate_prices_against_reference(
        df: pd.DataFrame,
        reference_gold_eur: Optional[float],
) -> pd.DataFrame:
    df = df.copy()
    df["reference_gold_eur"] = round(reference_gold_eur, 2) if reference_gold_eur else None

    if reference_gold_eur:
        df["premium_pct"] = df["sell_price"].apply(
            lambda x: round((x - reference_gold_eur) / reference_gold_eur * 100, 2)
            if pd.notna(x)
            else None
        )

    for idx, row in df.iterrows():
        sell = row.get("sell_price")

        if pd.isna(sell):
            df.at[idx, "ranking_eligible"] = False
            continue

        if reference_gold_eur:
            min_ok = reference_gold_eur * (1 + MIN_RETAIL_PREMIUM_PCT / 100)
            max_ok = reference_gold_eur * (1 + MAX_REASONABLE_PREMIUM_PCT / 100)

            if sell < min_ok:
                df.at[idx, "ranking_eligible"] = False
                df.at[idx, "confidence"] = "LOW"
                df.at[idx, "warning"] = (
                    f"Precio bajo referencia: {sell:.2f}€ < {min_ok:.2f}€"
                )
                df.at[idx, "status"] = "Revisar manualmente: posible recompra/precio genérico capturado"

            elif sell > max_ok:
                df.at[idx, "warning"] = f"Prima muy alta: {df.at[idx, 'premium_pct']:.2f}%"

    return df


def scrape_all() -> pd.DataFrame:
    rows = []

    reference_gold_eur, reference_gold_usd, eurusd = get_reference_gold_eur()

    if reference_gold_eur:
        print(
            f"Referencia GC=F: ${reference_gold_usd:.2f}/oz | "
            f"EURUSD {eurusd:.4f} | {reference_gold_eur:.2f} €/oz"
        )

    # Usa la lista de tiendas del monitor si está disponible (una sola lista que mantener)
    sites = ([t for t in MONITOR_CONFIG.get("tiendas_oro", SITES) if t.get("activa", True)]
             if MONITOR_CONFIG else SITES)
    for item in sites:
        site = item["site"]
        url = item["url"]

        producto = (MONITOR_CONFIG or {}).get("producto", "lingotes")
        # Los parsers específicos de Andorrano/Tu Oro Vale Más son solo de lingotes
        if producto == "lingotes" and site == "Andorrano":
            rows.extend(scrape_andorrano(url))
        elif producto == "lingotes" and site == "Tu Oro Vale Más":
            rows.extend(scrape_tu_oro_vale_mas(url))
        else:
            rows.extend(scrape_generic(site, url, reference_gold_eur, tienda=item))

    df = pd.DataFrame(rows)
    df = validate_prices_against_reference(df, reference_gold_eur)

    valid_sell = df[(df["sell_price"].notna()) & (df["ranking_eligible"] == True)].copy()

    if not valid_sell.empty:
        best_price = valid_sell["sell_price"].min()

        df["diff_vs_best"] = df.apply(
            lambda r: round(r["sell_price"] - best_price, 2)
            if pd.notna(r.get("sell_price")) and bool(r.get("ranking_eligible"))
            else None,
            axis=1,
        )

        df["ranking_compra"] = valid_sell["sell_price"].rank(method="dense", ascending=True)

    return df.sort_values(
        by=["ranking_eligible", "sell_price", "spread_pct"],
        ascending=[False, True, True],
        na_position="last",
    )


def save_history(df: pd.DataFrame) -> Tuple[str, str]:
    """Guarda SOLO la ejecución actual en /csv."""
    ensure_csv_dir()
    tag = timestamp_tag()
    last_path = os.path.join(CSV_DIR, "spread_gold_last_full.csv")
    run_path = os.path.join(CSV_DIR, f"spread_gold_{tag}.csv")

    df.to_csv(last_path, index=False, quoting=csv.QUOTE_ALL)
    df.to_csv(run_path, index=False, quoting=csv.QUOTE_ALL)

    return last_path, run_path


def print_summary(df: pd.DataFrame):
    valid = df[(df["sell_price"].notna()) & (df["ranking_eligible"] == True)].copy()

    print("\n" + "=" * 80)
    print("RESUMEN FINAL")
    print("=" * 80)

    if valid.empty:
        print("No hay precios válidos.")
        return

    best_buy = valid.sort_values("sell_price").iloc[0]

    print(
        f"MEJOR COMPRA FIABLE → "
        f"{best_buy['site']} | "
        f"{best_buy['brand']} | "
        f"{best_buy['sell_price']:.2f} €"
    )

    if pd.notna(best_buy.get("premium_pct")):
        print(f"PRIMA VS REFERENCIA → {best_buy['premium_pct']:.2f}%")

    if pd.notna(best_buy.get("spread_pct")):
        print(f"SPREAD → {best_buy['spread_pct']:.2f}% ({best_buy['alert']})")
    else:
        print("SPREAD → sin recompra fiable")

    print("\nRANKING FIABLE:")

    for _, row in valid.sort_values("sell_price").iterrows():
        diff = row.get("diff_vs_best")
        diff_txt = "mejor precio" if diff == 0 else f"+{diff:.2f} €"
        spread_txt = f"{row['spread_pct']:.2f}%" if pd.notna(row.get("spread_pct")) else "sin recompra fiable"
        premium_txt = f"prima {row['premium_pct']:.2f}%" if pd.notna(row.get("premium_pct")) else "prima N/D"

        print(
            f"- {row['site']} | "
            f"{row['brand']} | "
            f"{row['sell_price']:.2f} € | "
            f"{diff_txt} | "
            f"{premium_txt} | "
            f"spread {spread_txt}"
        )

    rejected = df[(df["sell_price"].notna()) & (df["ranking_eligible"] == False)].copy()
    if not rejected.empty:
        print("\nDESCARTADOS / REVISAR:")
        for _, row in rejected.iterrows():
            print(f"- {row['site']} | {row['brand']} | {row['sell_price']:.2f} € | {row['warning']}")

    print("=" * 80)


def main():
    df = scrape_all()

    columns = [
        "site",
        "brand",
        "product",
        "product_type",
        "sell_price",
        "reference_gold_eur",
        "premium_pct",
        "buyback_price",
        "buyback_source",
        "spread_eur",
        "spread_pct",
        "alert",
        "ranking_eligible",
        "diff_vs_best",
        "ranking_compra",
        "confidence",
        "warning",
        "status",
        "url",
        "timestamp",
    ]

    for col in columns:
        if col not in df.columns:
            df[col] = None

    df = df[columns]

    last_path, run_path = save_history(df)

    short_columns = [
        "site",
        "brand",
        "sell_price",
        "premium_pct",
        "ranking_eligible",
        "confidence",
        "warning",
        "status",
    ]

    df_short = df[short_columns].copy()
    df_short = df_short.rename(
        columns={
            "site": "tienda",
            "brand": "marca",
            "sell_price": "precio",
            "premium_pct": "prima_%",
            "ranking_eligible": "valida",
            "confidence": "confianza",
            "warning": "aviso",
            "status": "estado",
        }
    )

    pd.set_option("display.max_columns", None)
    pd.set_option("display.width", 150)
    pd.set_option("display.max_colwidth", 38)

    print("\nTABLA RESUMIDA")
    print("=" * 150)
    print(df_short.to_string(index=False))

    print_summary(df)

    print(f"\nCSV completo última ejecución: {last_path}")
    print(f"CSV completo de esta ejecución: {run_path}")
    print("Nota: no se ha leído ningún CSV anterior para calcular el ranking.")


if __name__ == "__main__":
    main()