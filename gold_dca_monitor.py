"""
Sistema DCA Oro v6.2 — Monitor con sistema de puntuación de 10 indicadores
=========================================================================
Mejoras respecto a v1:
  - Sistema de puntuación 0-19 puntos con 10 indicadores
  - Estocástico (14,3,3)
  - Bollinger Bands con detección de toque inferior
  - ATR adaptativo (dobla importe si volatilidad alta)
  - Divergencia MACD
  - Volumen relativo
  - RSI semanal (via yfinance weekly)
  - Distancia a EMA200
  - Soporte técnico (niveles clave XAUUSD)
  - Correlación DXY (USD index)
  - Decisión de importe por puntuación, no solo por % caída

Requisitos:
    pip install yfinance pandas anthropic schedule requests

Uso:
    python gold_dca_monitor.py
"""
import html

def esc(value):
    if value is None:
        return ""
    return html.escape(str(value))
import yfinance as yf
import pandas as pd
import anthropic
import schedule
import time
import json
import csv
import os
import re
import html
import requests
from bs4 import BeautifulSoup
import smtplib
from datetime import datetime
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

CSV_DIR = "csv"

def csv_path(filename):
    return os.path.join(CSV_DIR, filename)

# ══════════════════════════════════════════════════════════
# CONFIGURACIÓN — edita estos valores
# ══════════════════════════════════════════════════════════
CONFIG = {
    # API Keys — NUNCA compartas estas claves
    "anthropic_api_key": os.getenv("ANTHROPIC_API_KEY"),
    "telegram_token":    os.getenv("TELEGRAM_TOKEN_ORO"),
    "telegram_chat_id":  os.getenv("TELEGRAM_CHAT_ID_ORO"),

    # Email (alternativo a Telegram)
    "email_from":        os.getenv("EMAIL_FROM", ""),
    "email_to":          os.getenv("EMAIL_TO", ""),
    "email_password":    os.getenv("EMAIL_PASSWORD", ""),

    # Umbrales de caída semanal (%) para activar el análisis
    "umbral_minimo":     2.5,   # Por debajo de esto no analiza

    # Importes base por puntuación (€)
    # El sistema multiplica según la puntuación obtenida
    "importe_base":      300,   # 4-6 puntos → 300€
    "importe_medio":     500,   # 7-9 puntos → 500€
    "importe_fuerte":    1000,  # 10-13 puntos → 1000€
    "importe_maximo":    2000,  # 14+ puntos → 2000€

    # Niveles manuales de respaldo. El script calcula niveles dinámicos cada ejecución.
    "soportes":  [4561, 4463, 4381, 4252, 4100, 4031, 3925],
    "resistencias": [4660, 4740, 4882, 4895, 5101],
    "usar_niveles_dinamicos": True,
    "lookback_niveles": 180,

    # Seguridad: Claude puede reducir o mantener con score bajo, pero no aumentar.
    "min_score_para_aumentar_ia": 7,
    "vol_ratio_cap": 5.0,

    # Tiendas físicas / online para comparar oro físico 1 oz.
    # Se usa como complemento: ayuda a decidir DÓNDE comprar, no solo CUÁNDO.
    "scraping_tiendas_activo": True,
    "prima_maxima_normal_pct": 7.5,
    "prima_reducir_pct": 9.0,
    "prima_minima_retail_pct": 1.0,
    "prima_maxima_razonable_pct": 18.0,
    "prima_bloqueo_pct": 12.0,

    # Modo real: comprar lingotes completos de 1 oz, no importes pequeños.
    # El importe técnico queda como referencia de convicción; la acción principal será 0/1/2 onzas.
    "modo_lingote_1oz": True,
    "onzas_max_media": 1,       # score 7-9: comprar como máximo 1 oz
    "onzas_max_fuerte": 1,      # score 10-13: comprar 1 oz, salvo que ajustes manualmente
    "onzas_max_maxima": 2,      # score 14+: comprar hasta 2 oz si tu plan lo permite
    "score_min_compra_1oz": 7,
    "score_fisico_min_compra_1oz": 3,

    "csv_dir": CSV_DIR,
    "physical_debug_file": csv_path("debug_ofertas_oro_fisico.csv"),
    "physical_history_file": csv_path("historico_primas_oro_fisico.csv"),

    # Confirmación multiejecución: evita usar como definitiva una oferta que solo apareció una vez.
    # La primera ejecución puede recomendar “comprar si se confirma”; a partir de 2 ejecuciones coherentes sube confianza.
    "physical_consistency_min_runs": 2,
    "physical_consistency_price_tolerance_pct": 1.5,
    "physical_consistency_premium_min_pct": 1.0,
    "physical_consistency_premium_max_pct": 12.0,
    "physical_require_consistency_for_action": True,
    "precio_fisico_min": 3000,
    "precio_fisico_max": 7000,
    "tiendas_oro": [
        {"site": "Andorrano", "url": "https://www.andorrano-joyeria.com/precio-del-oro"},
        {"site": "Tu Oro Vale Más", "url": "https://www.tuorovalemas.com/lingotes-de-oro/"},
        {"site": "Degussa", "url": "https://shop.degussa-mp.es/oro/barras-oro"},
        {"site": "CIODE", "url": "https://ciode.es/categoria-producto/lingotes-de-oro/"},
    ],
    "marcas_lingote_1oz": [
        "valcambi",
        "pamp",
        "pamp suisse",
        "sempsa",
        "c hafner",
        "c.hafner",
        "hafner"
    ],
    "excluir_productos_oro": [
        "combibar", "combi bar", "combi-bar", "divisible", "fraccionable",
        "fraccionado", "gift", "regalo", "edición especial", "edicion especial"
    ],

    # Ventana de caída (días)
    "ventana_caida":     5,

    # Ticker oro
    "ticker":            "GC=F",

    # Log CSV
    "log_file":          csv_path("registro_dca_oro_v2.csv"),

    # Frecuencia de chequeo (minutos)
    "frecuencia_min":    60,

    # Debug: True = no envía alertas, solo imprime
    "debug":             os.getenv("GOLD_DCA_DEBUG", "false").lower() == "true",
}

# ══════════════════════════════════════════════════════════
# CLASE PRINCIPAL
# ══════════════════════════════════════════════════════════
class GoldDCAMonitorV2:

    def __init__(self, config):
        self.cfg = config
        os.makedirs(self.cfg.get("csv_dir", CSV_DIR), exist_ok=True)
        api_key = config.get("anthropic_api_key")
        self.client = anthropic.Anthropic(api_key=api_key) if api_key else None
        self.ultima_alerta = {}
        self._init_log()
        print("✅ Monitor DCA Oro v6.3 iniciado")
        print(f"   Chequeo cada {config['frecuencia_min']} min")
        print(f"   Umbral mínimo de caída: {config['umbral_minimo']}%\n")

    # ──────────────────────────────────────────────────────
    # LOG
    # ──────────────────────────────────────────────────────
    def _init_log(self):
        os.makedirs(self.cfg.get("csv_dir", CSV_DIR), exist_ok=True)
        if not os.path.exists(self.cfg["log_file"]):
            with open(self.cfg["log_file"], "w", newline="", encoding="utf-8") as f:
                csv.writer(f, quoting=csv.QUOTE_ALL).writerow([
                    "fecha", "precio_usd", "precio_eur", "caida_pct",
                    "puntuacion", "rsi_d", "rsi_w", "estoc_k", "estoc_d",
                    "macd_div", "bb_toca", "ema200_dist", "vol_ratio",
                    "atr_ratio", "en_soporte", "dxy_bajando",
                    "score_claude", "recomendacion", "importe", "comprado"
                ])
            print(f"📋 Log creado: {self.cfg['log_file']}")

    # ──────────────────────────────────────────────────────
    # DATOS
    # ──────────────────────────────────────────────────────
    def obtener_datos_diarios(self):
        try:
            df = yf.Ticker(self.cfg["ticker"]).history(period="1y", interval="1d")
            if df.empty:
                raise ValueError("Sin datos diarios")
            return df
        except Exception as e:
            print(f"❌ Error datos diarios: {e}")
            return None

    def obtener_datos_semanales(self):
        try:
            df = yf.Ticker(self.cfg["ticker"]).history(period="2y", interval="1wk")
            if df.empty:
                raise ValueError("Sin datos semanales")
            return df
        except Exception as e:
            print(f"❌ Error datos semanales: {e}")
            return None

    def obtener_dxy(self):
        """Obtiene el índice del dólar (DXY) para correlación inversa."""
        try:
            df = yf.Ticker("DX-Y.NYB").history(period="1mo", interval="1d")
            if df.empty:
                return None, None
            precio_hoy  = float(df["Close"].iloc[-1])
            precio_hace5 = float(df["Close"].iloc[-5]) if len(df) >= 5 else precio_hoy
            tendencia   = precio_hoy < precio_hace5  # True = DXY bajando = oro alcista
            return precio_hoy, tendencia
        except:
            return None, None

    def obtener_tipo_cambio(self):
        """
        Devuelve EURUSD: cuántos USD vale 1 EUR.
        Para convertir USD → EUR hay que dividir: precio_eur = precio_usd / eurusd.
        """
        try:
            df = yf.Ticker("EURUSD=X").history(period="5d", interval="1d")
            close = df["Close"].dropna() if not df.empty else pd.Series(dtype="float64")
            return float(close.iloc[-1]) if not close.empty else None
        except Exception as e:
            print(f"❌ Error EURUSD: {e}")
            return None

    def calcular_niveles_dinamicos(self, df, precio):
        """Calcula soportes/resistencias simples usando mínimos/máximos locales recientes."""
        if not self.cfg.get("usar_niveles_dinamicos", True):
            return self.cfg["soportes"], self.cfg["resistencias"]

        lookback = int(self.cfg.get("lookback_niveles", 180))
        data = df.tail(lookback).copy()
        if len(data) < 30:
            return self.cfg["soportes"], self.cfg["resistencias"]

        lows = data["Low"]
        highs = data["High"]

        local_lows = lows[(lows.shift(2) > lows) & (lows.shift(1) > lows) &
                          (lows.shift(-1) > lows) & (lows.shift(-2) > lows)]
        local_highs = highs[(highs.shift(2) < highs) & (highs.shift(1) < highs) &
                            (highs.shift(-1) < highs) & (highs.shift(-2) < highs)]

        soportes = list(local_lows[local_lows < precio].round(0).astype(int).unique())
        resistencias = list(local_highs[local_highs > precio].round(0).astype(int).unique())

        # Añadimos niveles manuales como respaldo, pero priorizamos cercanía.
        soportes += [s for s in self.cfg.get("soportes", []) if s < precio]
        resistencias += [r for r in self.cfg.get("resistencias", []) if r > precio]

        soportes = sorted(set(soportes), key=lambda x: abs(precio - x))[:7]
        resistencias = sorted(set(resistencias), key=lambda x: abs(precio - x))[:7]

        soportes = sorted(soportes, reverse=True) or self.cfg.get("soportes", [])
        resistencias = sorted(resistencias) or self.cfg.get("resistencias", [])
        return soportes, resistencias


    # ──────────────────────────────────────────────────────
    # PRECIOS FÍSICOS 1 OZ — SCRAPER DE TIENDAS v5
    # ──────────────────────────────────────────────────────
    def _normalizar_texto(self, text):
        return re.sub(r"\s+", " ", str(text or "").replace("\xa0", " ")).strip()

    def _euro_to_float(self, value):
        """Convierte textos tipo '4.240,49 €' a float."""
        if value is None:
            return None
        value = self._normalizar_texto(value).replace("€", "")
        match = re.search(r"\d{1,3}(?:\.\d{3})*,\d{2}|\d{4,5},\d{2}", value)
        if not match:
            return None
        return float(match.group(0).replace(".", "").replace(",", "."))

    def _precio_fisico_valido(self, price):
        return (
            price is not None
            and self.cfg.get("precio_fisico_min", 3000) <= price <= self.cfg.get("precio_fisico_max", 7000)
        )

    def _extraer_precios_fisicos(self, text):
        raw_prices = re.findall(
            r"\d{1,3}(?:\.\d{3})*,\d{2}\s*€|\d{4,5},\d{2}\s*€",
            text or "",
        )
        prices = []
        for raw in raw_prices:
            price = self._euro_to_float(raw)
            if self._precio_fisico_valido(price):
                prices.append(price)
        return sorted(set(prices))
    def _detectar_marca_lingote(self, text):
        t = (text or "").lower()

        if "valcambi" in t:
            return "Valcambi"

        if "pamp" in t:
            return "PAMP Suisse"

        if "sempsa" in t:
            return "SEMPSA"

        if "hafner" in t or "c hafner" in t or "c.hafner" in t:
            return "C Hafner"

        return None


    def _producto_excluido_oro(self, text):
        t = (text or "").lower()
        return any(term in t for term in self.cfg.get("excluir_productos_oro", []))

    def _es_lingote_1oz_objetivo(self, text):
        t = (text or "").lower()
        has_gold = "oro" in t or "gold" in t
        has_brand = self._detectar_marca_lingote(text) is not None
        has_oz = any(x in t for x in [
            "1 oz", "1oz", "1 onza", "una onza", "31,1", "31.1", "31,10", "31.10", "31,1035"
        ])
        bad_size = any(x in t for x in [
            "1/2 oz", "1/4 oz", "1/10 oz", "1/20 oz", "5 g", "5g", "10 g", "10g",
            "20 g", "20g", "50 g", "50g", "100 g", "100g", "250 g", "250g",
            "500 g", "500g", "1 kg", "1kg", "kilogramo"
        ])
        return has_gold and has_brand and has_oz and not bad_size and not self._producto_excluido_oro(text)

    def _extraer_nombre_producto_oro(self, text):
        clean = self._normalizar_texto(text)
        parts = re.split(r"\||\n|  +", clean)
        for part in parts:
            p = part.strip()
            lower = p.lower()
            if any(brand in lower for brand in self.cfg.get("marcas_lingote_1oz", [])):
                return p[:150]
        return clean[:150]

    def _fetch_soup(self, url):
        headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124 Safari/537.36",
            "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        }
        response = requests.get(url, headers=headers, timeout=25)
        response.raise_for_status()
        return BeautifulSoup(response.text, "html.parser")

    def _url_absoluta(self, href, base_url):
        if not href:
            return None
        return requests.compat.urljoin(base_url, href)

    def _extraer_product_links_oro(self, soup, base_url):
        """Busca enlaces a páginas de producto concretas. Es más fiable que leer una categoría completa."""
        links = []
        for a in soup.find_all("a", href=True):
            text = self._normalizar_texto(a.get_text(" ", strip=True))
            href = self._url_absoluta(a.get("href"), base_url)
            combo = f"{text} {href or ''}"
            if self._es_lingote_1oz_objetivo(combo):
                links.append({"url": href, "text": text})
        # quitar duplicados preservando orden
        seen = set()
        unique = []
        for item in links:
            if item["url"] and item["url"] not in seen:
                seen.add(item["url"])
                unique.append(item)
        return unique[:10]

    def _extraer_precio_json_ld(self, soup):
        """Intenta sacar precio de JSON-LD Product/Offer. Suele ser el precio de venta, no recompra."""
        prices = []
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(script.string or "")
            except Exception:
                continue
            stack = data if isinstance(data, list) else [data]
            while stack:
                obj = stack.pop()
                if isinstance(obj, dict):
                    offers = obj.get("offers")
                    if offers:
                        stack.extend(offers if isinstance(offers, list) else [offers])
                    price = obj.get("price") or obj.get("lowPrice") or obj.get("highPrice")
                    if price is not None:
                        try:
                            p = float(str(price).replace(".", "").replace(",", ".")) if "," in str(price) else float(price)
                            if self._precio_fisico_valido(p):
                                prices.append(p)
                        except Exception:
                            pass
                    for v in obj.values():
                        if isinstance(v, (dict, list)):
                            stack.append(v)
                elif isinstance(obj, list):
                    stack.extend(obj)
        return sorted(set(prices))

    def _extraer_bloques_producto_oro(self, soup, base_url):
        """Devuelve bloques de texto pequeños y fuentes. Evita usar la página completa como bloque."""
        blocks = []
        # 1) Filas de tablas: normalmente son las más fiables para compra/venta.
        for tr in soup.find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
            if len(cells) >= 2:
                blocks.append({"text": " | ".join(cells), "method": "table_row", "url": base_url})

        # 2) Tarjetas de producto: WooCommerce / grid / cards.
        selectors = [
            "li.product", "article.product", "div.product", "div.product-small",
            "div.product-grid-item", "div.card", "div.woocommerce ul.products li"
        ]
        for selector in selectors:
            for node in soup.select(selector):
                text = self._normalizar_texto(node.get_text(" ", strip=True))
                if 30 <= len(text) <= 1200:
                    link = node.find("a", href=True)
                    blocks.append({
                        "text": text,
                        "method": "product_card",
                        "url": self._url_absoluta(link.get("href"), base_url) if link else base_url,
                    })

        # 3) JSON-LD como bloque auxiliar. No se usa para recompra.
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(script.string or "")
                txt = json.dumps(data, ensure_ascii=False)
                if len(txt) <= 5000:
                    blocks.append({"text": txt, "method": "json_ld", "url": base_url})
            except Exception:
                pass

        seen = set()
        unique = []
        for b in blocks:
            key = (b["text"][:250], b.get("url"), b.get("method"))
            if key not in seen:
                seen.add(key)
                unique.append(b)
        return unique

    def _inferir_precios_producto_fisico(self, prices, method):
        """
        Devuelve venta/recompra con confianza.
        Regla clave: si el spread implícito es demasiado alto, asumimos que la recompra es genérica y NO fiable.
        """
        if not prices:
            return None, None, "sin precio", "LOW"
        prices = sorted(set(prices))
        if len(prices) == 1:
            return prices[0], None, "OK venta", "MEDIUM" if method != "json_ld" else "HIGH"
        if len(prices) == 2:
            buyback = min(prices)
            sell = max(prices)
            spread_pct = (sell - buyback) / sell * 100
            if spread_pct <= self.cfg.get("spread_verificado_max_pct", 7.0):
                return sell, buyback, "OK compra/recompra verificada", "HIGH"
            # Muy importante: no convertir precio genérico de compro-oro en spread real de lingote LBMA.
            return sell, None, f"OK venta; recompra descartada por spread genérico probable ({spread_pct:.2f}%)", "MEDIUM"
        # Si aparecen muchos precios, el bloque mezcla productos. Usamos venta mínima razonable si es una tarjeta/listado,
        # pero no inventamos recompra.
        sell = min(prices) if method in ("product_card", "json_ld") else max(prices)
        return sell, None, "OK venta; bloque con múltiples precios, recompra no fiable", "LOW"

    def _evaluar_consistencia_oferta(self, oferta):
        """Comprueba si una oferta física se parece a ejecuciones anteriores.

        Objetivo: evitar que un scraping puntual erróneo active una compra real.
        Cuenta la oferta actual como 1 y suma ejecuciones históricas coherentes
        de la misma tienda/marca con precio parecido y prima plausible.
        """
        min_runs = int(self.cfg.get("physical_consistency_min_runs", 2))
        tol_pct = float(self.cfg.get("physical_consistency_price_tolerance_pct", 1.5))
        min_premium = float(self.cfg.get("physical_consistency_premium_min_pct", 1.0))
        max_premium = float(self.cfg.get("physical_consistency_premium_max_pct", 12.0))

        if not oferta or oferta.get("sell_price") is None:
            return 0, False, "sin oferta"

        sell = float(oferta.get("sell_price"))
        premium = oferta.get("premium_pct")
        site = oferta.get("site")
        brand = oferta.get("brand")

        # Si la prima actual ya no es plausible, no hay consistencia válida.
        if premium is None or premium < min_premium or premium > max_premium:
            return 0, False, "prima fuera de rango de consistencia"

        count = 1  # ejecución actual
        path = self.cfg.get("physical_history_file", "historico_primas_oro_fisico.csv")

        try:
            if os.path.exists(path):
                hist = pd.read_csv(path)
                if not hist.empty:
                    for _, row in hist.tail(150).iterrows():
                        if str(row.get("site", "")) != str(site):
                            continue
                        if str(row.get("brand", "")) != str(brand):
                            continue

                        old_sell = pd.to_numeric(pd.Series([row.get("sell_price")]), errors="coerce").iloc[0]
                        old_premium = pd.to_numeric(pd.Series([row.get("premium_pct")]), errors="coerce").iloc[0]
                        if pd.isna(old_sell) or pd.isna(old_premium):
                            continue
                        if old_premium < min_premium or old_premium > max_premium:
                            continue

                        diff_pct = abs(float(old_sell) - sell) / sell * 100 if sell else 999
                        if diff_pct <= tol_pct:
                            count += 1
        except Exception as e:
            return count, count >= min_runs, f"no se pudo validar histórico: {e}"

        ok = count >= min_runs
        detail = f"{count}/{min_runs} ejecuciones coherentes"
        return count, ok, detail

    def _calcular_score_fisico(self, oferta):
        """Score 0-5 para calidad de la compra física."""
        if not oferta or oferta.get("sell_price") is None:
            return 0, "Sin oferta física fiable"
        score = 0
        razones = []
        premium = oferta.get("premium_pct")
        spread = oferta.get("spread_pct")
        brand = oferta.get("brand")
        if premium is not None:
            if premium < self.cfg.get("prima_excelente_pct", 5.0):
                score += 2; razones.append("prima excelente")
            elif premium <= self.cfg.get("prima_maxima_normal_pct", 9.0):
                score += 1; razones.append("prima razonable")
            else:
                razones.append("prima alta")
        if brand in ("Valcambi", "PAMP Suisse", "SEMPSA", "C Hafner"):
            score += 2; razones.append(f"marca líquida {brand}")
        if spread is not None and spread < self.cfg.get("spread_verificado_max_pct", 7.0):
            score += 1; razones.append("spread verificado <7%")
        elif oferta.get("buyback_price") is None:
            razones.append("recompra no verificada")
        return min(score, 5), ", ".join(razones)

    def _validar_oferta_contra_referencia(self, oferta, precio_ref_eur):
        """Descarta ofertas físicamente imposibles frente a la referencia GC=F/EURUSD.

        Una tienda fiable no debería vender un lingote 1 oz por debajo del valor
        teórico del oro más una pequeña prima mínima. Si ocurre, normalmente el
        scraper capturó recompra, precio por gramo o un valor genérico.
        """
        if not oferta or oferta.get("sell_price") is None or not precio_ref_eur:
            return oferta

        sell = oferta.get("sell_price")
        premium = (sell - precio_ref_eur) / precio_ref_eur * 100
        oferta["premium_pct"] = round(premium, 2)

        min_premium = self.cfg.get("prima_minima_retail_pct", 1.0)
        max_premium = self.cfg.get("prima_maxima_razonable_pct", 18.0)

        if premium < min_premium:
            oferta["ranking_eligible"] = False
            oferta["physical_confidence"] = "LOW"
            oferta["status"] = (
                f"Revisar manualmente: precio bajo referencia física "
                f"({premium:.2f}%). Posible recompra/precio genérico."
            )
            oferta["physical_score"] = 0
            oferta["physical_score_detail"] = "precio físico no plausible vs referencia"
        elif premium > max_premium:
            oferta["ranking_eligible"] = True
            oferta["status"] = f"Prima muy alta vs referencia ({premium:.2f}%)"
        else:
            oferta["ranking_eligible"] = True

        return oferta

    def _aplicar_freno_prima_fisica(self, importe_final, mejor_fisico):
        """Aplica hard rules de prima física al importe final."""
        if not mejor_fisico or importe_final <= 0:
            return importe_final, "sin ajuste físico"
        premium = mejor_fisico.get("premium_pct")
        if premium is None:
            return importe_final, "sin ajuste físico: prima no disponible"
        if premium > self.cfg.get("prima_bloqueo_pct", 12.0):
            return 0, f"compra bloqueada: prima física {premium:.2f}% > {self.cfg.get('prima_bloqueo_pct', 12.0)}%"
        if premium > self.cfg.get("prima_reducir_pct", 9.0):
            reducido = round((importe_final * 0.5) / 50) * 50
            return reducido, f"-50% por prima física alta ({premium:.2f}%)"
        return importe_final, "sin ajuste físico: prima OK"

    def obtener_precios_oro_fisico(self, precio_ref_eur):
        """
        Busca lingotes estándar 1 oz de Valcambi, PAMP Suisse y SEMPSA.
        v5 mejora la fiabilidad: prefiere páginas de producto, descarta recompras genéricas y guarda debug.
        """
        if not self.cfg.get("scraping_tiendas_activo", True):
            return []

        ofertas = []
        for tienda in self.cfg.get("tiendas_oro", []):
            site = tienda["site"]
            url = tienda["url"]
            try:
                soup = self._fetch_soup(url)
                blocks = self._extraer_bloques_producto_oro(soup, url)

                # Si es una categoría, rastreamos páginas de producto concretas para mejorar la prima.
                for link in self._extraer_product_links_oro(soup, url):
                    try:
                        psoup = self._fetch_soup(link["url"])
                        product_blocks = self._extraer_bloques_producto_oro(psoup, link["url"])
                        json_prices = self._extraer_precio_json_ld(psoup)
                        if json_prices:
                            product_blocks.insert(0, {
                                "text": f"{link['text']} precio JSON-LD {' '.join(str(p) for p in json_prices)} €",
                                "method": "json_ld",
                                "url": link["url"],
                                "forced_prices": json_prices,
                            })
                        blocks.extend(product_blocks)
                    except Exception:
                        continue

                for block_info in blocks:
                    block = block_info["text"]
                    method = block_info.get("method", "unknown")
                    source_url = block_info.get("url", url)
                    if not self._es_lingote_1oz_objetivo(block):
                        continue
                    prices = block_info.get("forced_prices") or self._extraer_precios_fisicos(block)
                    if not prices:
                        continue
                    sell_price, buyback_price, status, confidence = self._inferir_precios_producto_fisico(prices, method)
                    if not sell_price:
                        continue

                    spread_eur = None
                    spread_pct = None
                    if sell_price and buyback_price:
                        spread_eur = sell_price - buyback_price
                        spread_pct = spread_eur / sell_price * 100

                    prima_pct = None
                    if precio_ref_eur:
                        prima_pct = (sell_price - precio_ref_eur) / precio_ref_eur * 100

                    oferta = {
                        "site": site,
                        "brand": self._detectar_marca_lingote(block),
                        "product": self._extraer_nombre_producto_oro(block),
                        "sell_price": round(sell_price, 2),
                        "buyback_price": round(buyback_price, 2) if buyback_price else None,
                        "spread_eur": round(spread_eur, 2) if spread_eur is not None else None,
                        "spread_pct": round(spread_pct, 2) if spread_pct is not None else None,
                        "premium_pct": round(prima_pct, 2) if prima_pct is not None else None,
                        "physical_confidence": confidence,
                        "source_method": method,
                        "status": status,
                        "url": source_url,
                        "ranking_eligible": True,
                    }
                    oferta = self._validar_oferta_contra_referencia(oferta, precio_ref_eur)

                    consistency_count, consistency_ok, consistency_detail = self._evaluar_consistencia_oferta(oferta)
                    oferta["consistency_count"] = consistency_count
                    oferta["consistency_ok"] = consistency_ok
                    oferta["consistency_detail"] = consistency_detail

                    # La consistencia no descarta el dato si el precio es plausible,
                    # pero evita convertirlo en recomendación ejecutable sin confirmación.
                    if oferta.get("ranking_eligible", True) and not consistency_ok:
                        oferta["physical_confidence"] = "MEDIUM_PENDING"
                        oferta["status"] = f"{oferta.get('status', '')}; pendiente confirmación multiejecución ({consistency_detail})"
                    elif oferta.get("ranking_eligible", True) and consistency_ok and oferta.get("physical_confidence") in ("MEDIUM", "MEDIUM_PENDING"):
                        oferta["physical_confidence"] = "HIGH"

                    score_fisico, score_txt = self._calcular_score_fisico(oferta)
                    # Si la validación contra referencia ya la descartó, no reactivar el score.
                    if oferta.get("ranking_eligible") is False:
                        score_fisico, score_txt = 0, oferta.get("physical_score_detail", "oferta descartada")
                    oferta["physical_score"] = score_fisico
                    oferta["physical_score_detail"] = score_txt
                    oferta["matched_text"] = block[:500]
                    ofertas.append(oferta)
            except Exception as e:
                ofertas.append({
                    "site": site,
                    "brand": None,
                    "product": None,
                    "sell_price": None,
                    "buyback_price": None,
                    "spread_eur": None,
                    "spread_pct": None,
                    "premium_pct": None,
                    "physical_confidence": "LOW",
                    "physical_score": 0,
                    "physical_score_detail": "error scraping",
                    "source_method": "error",
                    "status": f"ERROR scraping: {e}",
                    "url": url,
                })

        # Quitar duplicados y ordenar por precio, pero manteniendo confianza/debug.
        clean = []
        seen = set()
        sites_with_offer = {o["site"] for o in ofertas if o.get("sell_price") is not None and o.get("ranking_eligible", True)}
        for o in ofertas:
            if o.get("sell_price") is None and o.get("site") in sites_with_offer:
                continue
            key = (o.get("site"), o.get("brand"), o.get("product"), o.get("sell_price"), o.get("url"))
            if key in seen:
                continue
            seen.add(key)
            clean.append(o)

        clean = sorted(clean, key=lambda x: (x.get("sell_price") is None, x.get("sell_price") or 999999, -x.get("physical_score", 0)))
        self._guardar_debug_ofertas_fisicas(clean, precio_ref_eur)
        return clean

    def _guardar_debug_ofertas_fisicas(self, ofertas, precio_ref_eur):
        path = self.cfg.get("physical_debug_file")
        if not path:
            return
        try:
            cols = [
                "timestamp", "precio_ref_eur", "site", "brand", "product", "sell_price",
                "buyback_price", "spread_pct", "premium_pct", "physical_score",
                "physical_confidence", "source_method", "status", "ranking_eligible", "consistency_count", "consistency_ok", "consistency_detail", "url", "matched_text"
            ]
            exists = os.path.exists(path)
            os.makedirs(self.cfg.get("csv_dir", CSV_DIR), exist_ok=True)
            with open(path, "a", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=cols, quoting=csv.QUOTE_ALL)
                if not exists:
                    writer.writeheader()
                ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                for o in ofertas:
                    row = {c: o.get(c, "") for c in cols}
                    row["timestamp"] = ts
                    row["precio_ref_eur"] = round(precio_ref_eur, 2) if precio_ref_eur else ""
                    writer.writerow(row)
        except Exception as e:
            print(f"⚠️ No pude guardar debug físico: {e}")

    def resumir_mejor_oferta_oro_fisico(self, ofertas):
        """Devuelve la mejor oferta válida.

        Prioriza ofertas plausibles contra spot. Si hay alguna con consistencia
        multiejecución, la usa primero; si no, devuelve la mejor plausible pero
        marcada como pendiente de confirmación.
        """
        validas = [o for o in ofertas if o.get("sell_price") is not None and o.get("ranking_eligible", True)]
        if not validas:
            return None

        consistentes = [o for o in validas if o.get("consistency_ok") is True]
        universo = consistentes if consistentes else validas

        BRAND_PRIORITY = {
            "Valcambi": 1,
            "PAMP Suisse": 2,
            "C Hafner": 3,
            "SEMPSA": 4,
        }

        return sorted(
            universo,
            key=lambda x: (
                x.get("sell_price") or 999999,
                BRAND_PRIORITY.get(x.get("brand"), 99),
                -(x.get("physical_score") or 0),
            )
        )[0]

    def registrar_historico_fisico(self, mejor_fisico, precio_ref_eur):
        """Guarda histórico de prima física para comparar si una prima futura es cara o barata."""
        path = self.cfg.get("physical_history_file", "historico_primas_oro_fisico.csv")
        try:
            exists = os.path.exists(path)
            cols = [
                "timestamp", "precio_ref_eur", "site", "brand", "product",
                "sell_price", "buyback_price", "premium_pct", "spread_pct",
                "physical_score", "physical_confidence", "consistency_count", "consistency_ok", "consistency_detail", "status", "url"
            ]
            os.makedirs(self.cfg.get("csv_dir", CSV_DIR), exist_ok=True)
            with open(path, "a", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=cols, quoting=csv.QUOTE_ALL)
                if not exists:
                    writer.writeheader()
                row = {c: "" for c in cols}
                row["timestamp"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                row["precio_ref_eur"] = round(precio_ref_eur, 2) if precio_ref_eur else ""
                if mejor_fisico:
                    for c in cols:
                        if c in mejor_fisico:
                            row[c] = mejor_fisico.get(c, "")
                writer.writerow(row)
        except Exception as e:
            print(f"⚠️ No pude guardar histórico físico: {e}")

    def calcular_indicadores(self, df):
        """Calcula todos los indicadores con pandas puro."""
        df = df.copy()
        close = df["Close"]
        high  = df["High"]
        low   = df["Low"]

        # ── RSI 14 ──────────────────────────────────────
        delta    = close.diff()
        gain     = delta.clip(lower=0)
        loss     = -delta.clip(upper=0)
        avg_gain = gain.ewm(com=13, adjust=False).mean()
        avg_loss = loss.ewm(com=13, adjust=False).mean()
        rs       = avg_gain / avg_loss.replace(0, float("nan"))
        df["rsi"] = 100 - (100 / (1 + rs))

        # ── MACD (12, 26, 9) ────────────────────────────
        ema12            = close.ewm(span=12, adjust=False).mean()
        ema26            = close.ewm(span=26, adjust=False).mean()
        df["macd"]       = ema12 - ema26
        df["macd_signal"]= df["macd"].ewm(span=9, adjust=False).mean()
        df["macd_hist"]  = df["macd"] - df["macd_signal"]

        # ── EMAs ────────────────────────────────────────
        df["ema20"]  = close.ewm(span=20,  adjust=False).mean()
        df["ema50"]  = close.ewm(span=50,  adjust=False).mean()
        df["ema200"] = close.ewm(span=200, adjust=False).mean()

        # ── ATR 14 ──────────────────────────────────────
        prev_close  = close.shift(1)
        tr          = pd.concat([
            high - low,
            (high - prev_close).abs(),
            (low  - prev_close).abs()
        ], axis=1).max(axis=1)
        df["atr"]      = tr.ewm(com=13, adjust=False).mean()
        df["atr_media"] = df["atr"].rolling(50).mean()

        # ── Bollinger Bands (20, 2σ) ─────────────────────
        df["bb_mid"]   = close.rolling(20).mean()
        bb_std         = close.rolling(20).std()
        df["bb_upper"] = df["bb_mid"] + 2 * bb_std
        df["bb_lower"] = df["bb_mid"] - 2 * bb_std

        # ── Estocástico (14, 3) ──────────────────────────
        low14  = low.rolling(14).min()
        high14 = high.rolling(14).max()
        rango  = (high14 - low14).replace(0, float("nan"))
        df["stoch_k"] = 100 * (close - low14) / rango
        df["stoch_d"] = df["stoch_k"].rolling(3).mean()

        # ── Volumen relativo ─────────────────────────────
        df["vol_media"]  = df["Volume"].rolling(20).mean()
        df["vol_ratio"]  = df["Volume"] / df["vol_media"].replace(0, float("nan"))

        return df

    # ──────────────────────────────────────────────────────
    # SISTEMA DE PUNTUACIÓN (0 – 19 puntos)
    # ──────────────────────────────────────────────────────
    def calcular_puntuacion(self, df_d, df_w, dxy_bajando):
        """
        Calcula la puntuación de compra basada en 10 indicadores.
        Devuelve (puntuacion, detalle_dict)
        """
        ultima  = df_d.iloc[-1]
        pen_ult = df_d.iloc[-2]  # penúltima vela
        precio  = float(ultima["Close"])
        detalle = {}
        puntos  = 0

        # ── 1. RSI DIARIO (0-2 pts) ──────────────────────
        rsi_d = float(ultima["rsi"])
        if rsi_d < 25:
            p = 2; txt = f"RSI diario {rsi_d:.1f} — sobreventa extrema ✅✅"
        elif rsi_d < 35:
            p = 2; txt = f"RSI diario {rsi_d:.1f} — sobreventa ✅✅"
        elif rsi_d < 45:
            p = 1; txt = f"RSI diario {rsi_d:.1f} — zona de interés ✅"
        else:
            p = 0; txt = f"RSI diario {rsi_d:.1f} — neutral/alto"
        puntos += p
        detalle["rsi_diario"] = {"pts": p, "valor": rsi_d, "txt": txt}

        # ── 2. RSI SEMANAL (0-2 pts) ─────────────────────
        rsi_w = None
        if df_w is not None and "rsi" in df_w.columns:
            rsi_w = float(df_w["rsi"].iloc[-1])
            if rsi_w < 40:
                p = 2; txt = f"RSI semanal {rsi_w:.1f} — señal histórica fuerte ✅✅"
            elif rsi_w < 50:
                p = 1; txt = f"RSI semanal {rsi_w:.1f} — zona de interés ✅"
            else:
                p = 0; txt = f"RSI semanal {rsi_w:.1f} — alto"
        else:
            p = 0; txt = "RSI semanal no disponible"
        puntos += p
        detalle["rsi_semanal"] = {"pts": p, "valor": rsi_w, "txt": txt}

        # ── 3. ESTOCÁSTICO (0-2 pts) ─────────────────────
        stoch_k = float(ultima["stoch_k"]) if not pd.isna(ultima["stoch_k"]) else 50
        stoch_d = float(ultima["stoch_d"]) if not pd.isna(ultima["stoch_d"]) else 50
        stoch_k_prev = float(pen_ult["stoch_k"]) if not pd.isna(pen_ult["stoch_k"]) else 50
        cruce_alcista = stoch_k > stoch_d and stoch_k_prev <= float(pen_ult["stoch_d"]) if not pd.isna(pen_ult["stoch_d"]) else False

        if stoch_k < 20 and cruce_alcista:
            p = 2; txt = f"Estocástico {stoch_k:.1f} — sobreventa + cruce alcista ✅✅"
        elif stoch_k < 20:
            p = 1; txt = f"Estocástico {stoch_k:.1f} — sobreventa, espera cruce ✅"
        elif stoch_k < 30 and cruce_alcista:
            p = 1; txt = f"Estocástico {stoch_k:.1f} — zona baja + cruce ✅"
        else:
            p = 0; txt = f"Estocástico {stoch_k:.1f} — neutral"
        puntos += p
        detalle["estocastico"] = {"pts": p, "k": stoch_k, "d": stoch_d, "txt": txt}

        # ── 4. BOLLINGER BANDS (0-2 pts) ─────────────────
        bb_lower = float(ultima["bb_lower"])
        bb_mid   = float(ultima["bb_mid"])
        toca_bb  = precio <= bb_lower * 1.005
        bajo_bb  = precio < bb_lower
        # ¿Vela anterior estaba bajo BB y esta vuelve dentro?
        rebote_bb = float(pen_ult["Close"]) < float(pen_ult["bb_lower"]) and precio > bb_lower

        if rebote_bb:
            p = 2; txt = f"BB: rebote confirmado desde banda inferior ✅✅"
        elif bajo_bb:
            p = 2; txt = f"BB: precio bajo banda inferior ${bb_lower:.0f} ✅✅"
        elif toca_bb:
            p = 1; txt = f"BB: precio tocando banda inferior ✅"
        else:
            dist_bb = (precio - bb_lower) / bb_lower * 100
            p = 0; txt = f"BB: {dist_bb:.1f}% sobre banda inferior"
        puntos += p
        detalle["bollinger"] = {"pts": p, "bb_lower": bb_lower, "precio": precio, "txt": txt}

        # ── 5. DISTANCIA EMA200 (0-3 pts) ────────────────
        ema200    = float(ultima["ema200"])
        dist_ema  = (precio - ema200) / ema200 * 100

        if dist_ema <= 0:
            p = 3; txt = f"Precio BAJO EMA200 — soporte institucional ✅✅✅"
        elif dist_ema <= 2:
            p = 3; txt = f"Precio a {dist_ema:.1f}% de EMA200 — zona óptima ✅✅✅"
        elif dist_ema <= 5:
            p = 2; txt = f"Precio a {dist_ema:.1f}% de EMA200 — zona buena ✅✅"
        elif dist_ema <= 10:
            p = 1; txt = f"Precio a {dist_ema:.1f}% de EMA200 — zona interés ✅"
        else:
            p = 0; txt = f"Precio a {dist_ema:.1f}% de EMA200 — alejado"
        puntos += p
        detalle["ema200"] = {"pts": p, "ema200": ema200, "dist_pct": dist_ema, "txt": txt}

        # ── 6. MACD DIVERGENCIA (0-1 pt) ─────────────────
        hist_actual = float(ultima["macd_hist"])
        hist_prev   = float(pen_ult["macd_hist"])
        divergencia = hist_actual < 0 and hist_actual > hist_prev  # negativo pero mejorando

        if divergencia:
            p = 1; txt = f"MACD: histograma negativo mejorando — agotamiento bajista ✅"
        elif float(ultima["macd"]) > float(ultima["macd_signal"]) and hist_actual > 0:
            p = 1; txt = f"MACD: alcista con histograma positivo ✅"
        else:
            p = 0; txt = f"MACD: sin señal de reversión"
        puntos += p
        detalle["macd"] = {"pts": p, "hist": hist_actual, "txt": txt}

        # ── 7. ATR ADAPTATIVO (0-1 pt) ───────────────────
        atr_actual = float(ultima["atr"])
        atr_media  = float(ultima["atr_media"]) if not pd.isna(ultima["atr_media"]) else atr_actual
        atr_ratio  = atr_actual / atr_media if atr_media > 0 else 1.0

        if atr_ratio >= 1.5:
            p = 1; txt = f"ATR {atr_ratio:.1f}x sobre media — corrección intensa, buena oportunidad ✅"
        else:
            p = 0; txt = f"ATR {atr_ratio:.1f}x sobre media — volatilidad normal"
        puntos += p
        detalle["atr"] = {"pts": p, "atr": atr_actual, "ratio": atr_ratio, "txt": txt}

        # ── 8. VOLUMEN RELATIVO (0-1 pt) ─────────────────
        vol_ratio_raw = float(ultima["vol_ratio"]) if not pd.isna(ultima["vol_ratio"]) else 1.0
        vol_ratio = min(vol_ratio_raw, float(self.cfg.get("vol_ratio_cap", 5.0)))

        if vol_ratio_raw < 0.7:
            p = 1; txt = f"Volumen bajo ({vol_ratio_raw:.1f}x) en caída — vendedores débiles ✅"
        elif vol_ratio_raw > 2.5:
            txt_cap = f"{vol_ratio:.1f}x cap" if vol_ratio_raw != vol_ratio else f"{vol_ratio:.1f}x"
            p = 1; txt = f"Volumen muy alto ({txt_cap}; raw {vol_ratio_raw:.1f}x) — posible capitulación ✅"
        else:
            p = 0; txt = f"Volumen normal ({vol_ratio_raw:.1f}x)"
        puntos += p
        detalle["volumen"] = {"pts": p, "ratio": vol_ratio_raw, "ratio_cap": vol_ratio, "txt": txt}

        # ── 9. SOPORTE TÉCNICO (0-2 pts) ─────────────────
        soportes = self.cfg["soportes"]
        en_soporte = False
        soporte_cercano = None

        for s in sorted(soportes, reverse=True):
            dist = (precio - s) / s * 100
            if -1.0 <= dist <= 2.0:  # dentro del 2% del soporte
                en_soporte = True
                soporte_cercano = s
                break

        if en_soporte and precio <= soporte_cercano * 1.005:
            p = 3; txt = f"Precio en soporte clave ${soporte_cercano} — muy cerca (<0.5%) ✅✅✅"
        elif en_soporte:
            p = 1; txt = f"Precio cerca de soporte ${soporte_cercano} ✅"
        else:
            # Soporte más cercano por debajo
            soporte_bajo = max([s for s in soportes if s < precio], default=None)
            p = 0; txt = f"Sin soporte inmediato (próximo: ${soporte_bajo})"
        puntos += p
        detalle["soporte"] = {"pts": p, "soporte": soporte_cercano, "txt": txt}

        # ── 10. DXY (0-2 pts) ────────────────────────────
        if dxy_bajando is True:
            p = 2; txt = "DXY bajando — dólar débil, favorable para oro ✅✅"
        elif dxy_bajando is False:
            p = 0; txt = "DXY subiendo — dólar fuerte, presiona al oro"
        else:
            p = 0; txt = "DXY no disponible"
        puntos += p
        detalle["dxy"] = {"pts": p, "bajando": dxy_bajando, "txt": txt}

        return puntos, detalle

    def decidir_importe(self, puntuacion):
        """Decide el importe de compra según puntuación."""
        if puntuacion >= 14:
            return self.cfg["importe_maximo"],  "COMPRA MÁXIMA 🏆"
        elif puntuacion >= 10:
            return self.cfg["importe_fuerte"],  "COMPRA FUERTE ✅✅"
        elif puntuacion >= 7:
            return self.cfg["importe_medio"],   "COMPRA MEDIA ✅"
        elif puntuacion >= 4:
            return self.cfg["importe_base"],    "COMPRA BASE"
        else:
            return 0, "ESPERAR ⏳"

    # ──────────────────────────────────────────────────────
    # ANÁLISIS CLAUDE (complementa la puntuación)
    # ──────────────────────────────────────────────────────
    def analizar_con_claude(self, precio, caida_pct, puntuacion, detalle, dxy_precio):
        """Claude analiza el contexto macro + técnico."""

        resumen_indicadores = "\n".join([
            f"  - {k}: {v['txt']} ({v['pts']} pts)"
            for k, v in detalle.items()
        ])

        prompt = f"""
Eres un analista técnico y macro experto en oro (XAU/USD). Tu rol es complementar un sistema de puntuación técnica con contexto macro y matices cualitativos.

DATOS TÉCNICOS (ya calculados):
- Precio actual: ${precio:.2f} USD/oz
- Caída últimos 5 días: {caida_pct:.2f}%
- Puntuación técnica: {puntuacion}/19 puntos

DESGLOSE DE INDICADORES:
{resumen_indicadores}

DXY (Índice Dólar): {"${:.2f}".format(dxy_precio) if dxy_precio else "no disponible"}

CONTEXTO MACRO CONOCIDO (mayo 2026):
- ATH oro: $5.595 (29 enero 2026)
- Precio actual vs ATH: -{((5595 - precio) / 5595 * 100):.1f}%
- Fed manteniendo tipos 3.50-3.75%
- Bancos centrales comprando ~755 toneladas/año
- Tensiones Estrecho de Ormuz activas
- JPMorgan objetivo Q4 2026: $5.000/oz

INVERSOR: tiene liquidez disponible y quiere comprar oro físico en Madrid en lingotes completos de 1 oz. No quiere recomendaciones de 300€ o 500€ como compra final; esos importes son solo referencia de convicción. La recomendación debe indicar si comprar 0, 1 o más onzas y si conviene reservar liquidez para una segunda entrada.

Responde ÚNICAMENTE en JSON exacto, sin texto adicional:
{{
  "confirmacion": <true|false, confirmas la señal técnica>,
  "contexto_macro": "<Una frase sobre el contexto macro ahora mismo>",
  "riesgo_principal": "<El mayor riesgo a vigilar>",
  "catalizador_positivo": "<Qué podría hacer subir el oro próximas semanas>",
  "ajuste_importe": <-1|0|1, -1=reduce importe, 0=mantén, 1=aumenta>,
  "nota_final": "<Consejo específico en una frase>"
}}
"""
        if self.client is None:
            return {
                "confirmacion": True,
                "contexto_macro": "Claude no configurado: falta ANTHROPIC_API_KEY",
                "riesgo_principal": "Revisa manualmente la señal antes de comprar",
                "catalizador_positivo": "No evaluado",
                "ajuste_importe": 0,
                "nota_final": "Usa solo la puntuación técnica hasta configurar Claude"
            }

        try:
            response = self.client.messages.create(
                model="claude-sonnet-4-5",
                max_tokens=600,
                messages=[{"role": "user", "content": prompt}]
            )
            texto = response.content[0].text.strip()
            texto = texto.replace("```json", "").replace("```", "").strip()
            return json.loads(texto)
        except Exception as e:
            print(f"❌ Error Claude API: {e}")
            return {
                "confirmacion": True,
                "contexto_macro": "No disponible",
                "riesgo_principal": "Analiza manualmente",
                "catalizador_positivo": "No disponible",
                "ajuste_importe": 0,
                "nota_final": "Revisa el gráfico en TradingView"
            }

    def decidir_accion_lingote_1oz(self, puntuacion, mejor_fisico):
        """
        Traduce la señal técnica a una acción compatible con oro físico real:
        comprar lingotes completos de 1 oz, no importes pequeños.
        """
        if not self.cfg.get("modo_lingote_1oz", True):
            return {
                "onzas": 0,
                "accion": "Modo 1 oz desactivado",
                "detalle": "Se usa el importe DCA clásico en euros.",
                "conviccion": "N/D",
            }

        if not mejor_fisico or mejor_fisico.get("sell_price") is None:
            return {
                "onzas": 0,
                "accion": "NO COMPRAR TODAVÍA",
                "detalle": "No hay precio físico fiable de lingote 1 oz. Confirma tienda/precio antes de ejecutar.",
                "conviccion": "BAJA",
            }

        premium = mejor_fisico.get("premium_pct")
        physical_score = mejor_fisico.get("physical_score", 0) or 0
        precio_lingote = mejor_fisico.get("sell_price")
        consistency_ok = bool(mejor_fisico.get("consistency_ok", False))
        consistency_detail = mejor_fisico.get("consistency_detail", "sin validación histórica")

        if premium is not None and premium > self.cfg.get("prima_bloqueo_pct", 12.0):
            return {
                "onzas": 0,
                "accion": "NO COMPRAR",
                "detalle": f"Prima física demasiado alta ({premium:.2f}%). Esperar normalización del mercado físico.",
                "conviccion": "BLOQUEADA",
            }

        if physical_score < self.cfg.get("score_fisico_min_compra_1oz", 3):
            return {
                "onzas": 0,
                "accion": "ESPERAR / CONFIRMAR PRECIO",
                "detalle": f"Score físico {physical_score}/5 insuficiente. Mejor confirmar precio y disponibilidad por teléfono.",
                "conviccion": "BAJA",
            }

        requiere_consistencia = self.cfg.get("physical_require_consistency_for_action", True)
        if requiere_consistencia and not consistency_ok:
            # No bloquea la oportunidad técnica, pero cambia la recomendación a ejecución condicionada.
            if puntuacion >= self.cfg.get("score_min_compra_1oz", 7):
                return {
                    "onzas": 1,
                    "accion": "COMPRAR 1 OZ SI PRECIO SE CONFIRMA",
                    "detalle": f"Oferta plausible, pero aún sin confirmación multiejecución ({consistency_detail}). Verifica precio final/stock antes de pagar.",
                    "conviccion": "MEDIA/PENDIENTE",
                    "coste_estimado": round(precio_lingote or 0, 2),
                    "precio_lingote": precio_lingote,
                }
            return {
                "onzas": 0,
                "accion": "ESPERAR / CONFIRMAR PRECIO",
                "detalle": f"Oferta pendiente de confirmación multiejecución ({consistency_detail}).",
                "conviccion": "BAJA",
            }

        if puntuacion < self.cfg.get("score_min_compra_1oz", 7):
            return {
                "onzas": 0,
                "accion": "ESPERAR",
                "detalle": "La señal técnica aún no justifica comprar una onza completa.",
                "conviccion": "BAJA",
            }

        if puntuacion >= 14:
            onzas = int(self.cfg.get("onzas_max_maxima", 2))
            conv = "ALTA"
            accion = f"COMPRAR {onzas} OZ" if onzas > 1 else "COMPRAR 1 OZ"
            detalle = "Señal técnica muy fuerte. Compra agresiva, siempre dentro de tu plan de liquidez."
        elif puntuacion >= 10:
            onzas = int(self.cfg.get("onzas_max_fuerte", 1))
            conv = "MEDIA/ALTA"
            accion = f"COMPRAR {onzas} OZ" if onzas > 1 else "COMPRAR 1 OZ"
            detalle = "Señal fuerte. Comprar una onza y reservar liquidez para una segunda entrada si continúa la caída."
        else:
            onzas = int(self.cfg.get("onzas_max_media", 1))
            conv = "MEDIA"
            accion = "COMPRAR 1 OZ" if onzas >= 1 else "ESPERAR"
            detalle = "Entrada parcial: comprar una onza ahora y reservar liquidez por si el precio extiende la corrección."

        coste_estimado = (precio_lingote or 0) * onzas
        if premium is not None and premium > self.cfg.get("prima_reducir_pct", 9.0):
            # En modo 1 oz no tiene sentido reducir a 0.5 oz; se reduce el número de onzas o se bloquea si solo era 1.
            if onzas > 1:
                onzas = max(1, onzas // 2)
                accion = f"COMPRAR {onzas} OZ"
                detalle += f" Prima alta ({premium:.2f}%): se reduce el número de onzas."
            else:
                onzas = 0
                accion = "ESPERAR"
                detalle = f"Prima alta ({premium:.2f}%): no compensa comprar 1 oz completa ahora."
                conv = "BAJA"
            coste_estimado = (precio_lingote or 0) * onzas

        return {
            "onzas": onzas,
            "accion": accion,
            "detalle": detalle,
            "conviccion": conv,
            "coste_estimado": round(coste_estimado, 2),
            "precio_lingote": precio_lingote,
        }

    # ──────────────────────────────────────────────────────
    # NOTIFICACIONES
    # ──────────────────────────────────────────────────────

    def _tg_escape(self, value):
        """Escapa texto dinámico para Telegram HTML. Mantiene nuestras etiquetas <b>/<a> solo donde las ponemos nosotros."""
        return html.escape(str(value if value is not None else ""), quote=False)

    def _limpiar_html_telegram(self, mensaje):
        """Escapa cualquier '<' residual que no sea una etiqueta HTML permitida por Telegram."""
        msg = str(mensaje or "")
        # Evita casos como '(<0.5%)' que Telegram interpreta como una etiqueta HTML inválida.
        msg = re.sub(r"<(?!/?(?:b|strong|i|em|u|s|strike|del|code|pre|a)(?:\s+href=|>|\s))", "&lt;", msg, flags=re.IGNORECASE)
        return msg

    def formatear_mensaje(self, precio, precio_eur, caida_pct, puntuacion,
                           detalle, importe, decision, analisis_claude, ofertas_fisicas=None):
        """Genera el mensaje de Telegram con toda la información."""

        esc = self._tg_escape
        barra = self._barra_puntuacion(puntuacion, 19)

        # Detalle indicadores formateado
        ind_txt = ""
        iconos = {
            "rsi_diario":  "📊",
            "rsi_semanal": "📈",
            "estocastico": "🎯",
            "bollinger":   "〰️",
            "ema200":      "📉",
            "macd":        "⚡",
            "atr":         "💨",
            "volumen":     "📦",
            "soporte":     "🏗️",
            "dxy":         "💵",
        }
        for k, v in detalle.items():
            icono = iconos.get(k, "•")
            pts_str = f"+{v['pts']}" if v['pts'] > 0 else "0"
            ind_txt += f"{icono} {esc(v['txt'])} <b>[{pts_str}]</b>\n"

        # Emoji decisión
        if puntuacion >= 14:
            emoji_dec = "🏆"
        elif puntuacion >= 10:
            emoji_dec = "✅✅"
        elif puntuacion >= 7:
            emoji_dec = "✅"
        elif puntuacion >= 4:
            emoji_dec = "🟡"
        else:
            emoji_dec = "⏳"

        # Ajuste Claude controlado:
        # - Si la puntuación técnica es baja, Claude NO puede aumentar el importe.
        aj_original = int(analisis_claude.get("ajuste_importe", 0) or 0)
        min_score_ia = self.cfg.get("min_score_para_aumentar_ia", 7)
        aj = min(aj_original, 0) if puntuacion < min_score_ia else aj_original

        importe_final = importe
        if aj == 1 and importe > 0:
            importe_final = min(importe * 1.5, self.cfg["importe_maximo"])
        elif aj == -1 and importe > 0:
            importe_final = max(importe * 0.5, self.cfg["importe_base"])
        importe_final = round(importe_final / 50) * 50

        # Freno por prima física: se aplica DESPUÉS del ajuste IA.
        mejor_fisico_tmp = self.resumir_mejor_oferta_oro_fisico(ofertas_fisicas or [])
        importe_final, ajuste_fisico_txt = self._aplicar_freno_prima_fisica(importe_final, mejor_fisico_tmp)
        importe_final = round(importe_final / 50) * 50

        if aj == 1:
            ajuste_txt = "+50% por análisis IA"
        elif aj == -1:
            ajuste_txt = "-50% por análisis IA"
        elif aj_original == 1 and aj == 0:
            ajuste_txt = f"sin aumento IA: score técnico < {min_score_ia}/19"
        else:
            ajuste_txt = "sin ajuste IA"

        precio_eur_msg = f"{precio_eur:.0f}€" if precio_eur is not None else "N/D€"

        mejor_fisico = mejor_fisico_tmp
        accion_fisica = self.decidir_accion_lingote_1oz(puntuacion, mejor_fisico)
        if mejor_fisico:
            prima = mejor_fisico.get("premium_pct")
            prima_txt = f"{prima:.2f}%" if prima is not None else "N/D"
            spread = mejor_fisico.get("spread_pct")
            spread_txt = f"{spread:.2f}%" if spread is not None else "N/D"
            alerta_prima = "⚠️ prima alta" if prima is not None and prima > self.cfg.get("prima_maxima_normal_pct", 9.0) else "OK"
            fisico_txt = f"""
━━━━━━━━━━━━━━━━━━━━━
🏪 <b>MEJOR OFERTA FÍSICA 1 OZ</b>
━━━━━━━━━━━━━━━━━━━━━
🏬 Tienda: <b>{esc(mejor_fisico.get('site'))}</b>
🏷️ Producto: <b>{esc(mejor_fisico.get('brand'))} — {esc(mejor_fisico.get('product'))}</b>
💶 Precio tienda: <b>{mejor_fisico.get('sell_price'):.2f}€</b>
📌 Prima vs referencia: <b>{prima_txt}</b> ({alerta_prima})
♻️ Spread recompra: <b>{spread_txt}</b>
📊 Score físico: <b>{mejor_fisico.get('physical_score', 0)}/5</b> | Confianza: <b>{esc(mejor_fisico.get('physical_confidence', 'N/D'))}</b>
🧪 Consistencia: <b>{esc(mejor_fisico.get('consistency_detail', 'N/D'))}</b>
🔎 Validación: <b>{esc(mejor_fisico.get('status', 'N/D'))}</b>
"""
        else:
            fisico_txt = """
━━━━━━━━━━━━━━━━━━━━━
🏪 <b>MEJOR OFERTA FÍSICA 1 OZ</b>
━━━━━━━━━━━━━━━━━━━━━
No se encontró precio físico fiable en las tiendas configuradas.
"""

        mensaje = f"""
🥇 <b>ALERTA DCA ORO — {datetime.now().strftime('%d/%m/%Y %H:%M')}</b>

💰 Precio: <b>${precio:.0f}</b> USD/oz (<b>{precio_eur_msg}</b>/oz)
📉 Caída {self.cfg['ventana_caida']}d: <b>{caida_pct:.2f}%</b>

{emoji_dec} <b>Puntuación: {puntuacion}/19</b>
{barra}

━━━━━━━━━━━━━━━━━━━━━
📊 <b>INDICADORES</b>
━━━━━━━━━━━━━━━━━━━━━
{ind_txt}
━━━━━━━━━━━━━━━━━━━━━
🤖 <b>ANÁLISIS CLAUDE</b>
━━━━━━━━━━━━━━━━━━━━━
📌 Macro: {esc(analisis_claude.get('contexto_macro', 'N/A'))}
⚠️ Riesgo: {esc(analisis_claude.get('riesgo_principal', 'N/A'))}
🚀 Catalizador: {esc(analisis_claude.get('catalizador_positivo', 'N/A'))}
💡 {esc(analisis_claude.get('nota_final', 'N/A'))}
{fisico_txt}
━━━━━━━━━━━━━━━━━━━━━
🎯 <b>ACCIÓN SUGERIDA PARA ORO FÍSICO</b>
🧱 Acción: <b>{esc(accion_fisica.get('accion'))}</b>
📊 Convicción: <b>{esc(accion_fisica.get('conviccion'))}</b>
💶 Coste estimado: <b>{accion_fisica.get('coste_estimado', 0):.2f}€</b>
💡 {esc(accion_fisica.get('detalle'))}

📌 Referencia técnica anterior: <b>{esc(decision)}</b> / {importe}€
🤖 Ajuste IA: <b>{esc(ajuste_txt)}</b>
🏪 Freno físico: <b>{esc(ajuste_fisico_txt)}</b>
━━━━━━━━━━━━━━━━━━━━━

🔗 <a href="https://www.tradingview.com/chart/?symbol=TVC:GOLD">Ver gráfico TradingView</a>
"""
        importe_operativo = accion_fisica.get("coste_estimado", importe_final) if self.cfg.get("modo_lingote_1oz", True) else importe_final
        return mensaje.strip(), importe_operativo

    def _barra_puntuacion(self, pts, maximo):
        """Genera barra visual de puntuación."""
        llenos  = int(pts / maximo * 10)
        vacios  = 10 - llenos
        color   = "🟢" if pts >= 10 else "🟡" if pts >= 6 else "🔴"
        return f"{color} [{'█' * llenos}{'░' * vacios}] {pts}/{maximo}"

    def _mensaje_debug_telegram_plain(self, mensaje_html):
        """Convierte el HTML de Telegram en texto limpio para verlo en consola cuando debug=True.

        Telegram necesita las etiquetas <b> y <a> para formatear el mensaje real.
        En modo debug no enviamos a Telegram, así que mostramos una versión sin etiquetas.
        """
        msg = str(mensaje_html or "")

        # Convertir enlaces HTML a texto legible: Texto (URL)
        msg = re.sub(
            r"""<a\s+href=['"]([^'"]+)['"]>(.*?)</a>""",
            lambda m: f"{m.group(2)} ({m.group(1)})",
            msg,
            flags=re.IGNORECASE | re.DOTALL,
        )

        # Quitar negritas/cursivas/código y cualquier otra etiqueta HTML sencilla.
        msg = re.sub(r"</?(b|strong|i|em|u|code)>", "", msg, flags=re.IGNORECASE)
        msg = re.sub(r"<[^>]+>", "", msg)

        # Desescapar entidades HTML si las hubiera.
        msg = html.unescape(msg)
        return msg.strip()

    def enviar_telegram(self, mensaje):
        if self.cfg["debug"]:
            mensaje_debug = self._mensaje_debug_telegram_plain(mensaje)
            print(
                f"\n{'='*60}\n"
                "[TELEGRAM DEBUG — NO SE ENVÍA A TELEGRAM]\n"
                "Modo debug activo. Para enviar: export GOLD_DCA_DEBUG=false\n"
                f"{mensaje_debug}\n"
                f"{'='*60}\n"
            )
            return True

        token = self.cfg.get("telegram_token")
        chat_id = self.cfg.get("telegram_chat_id")
        if not token or not chat_id:
            print("❌ Telegram no enviado: faltan TELEGRAM_TOKEN_ORO o TELEGRAM_CHAT_ID_ORO")
            print("   Exporta, por ejemplo:")
            print("   export TELEGRAM_TOKEN_ORO='tu_token'")
            print("   export TELEGRAM_CHAT_ID_ORO='tu_chat_id'")
            return False

        try:
            url = f"https://api.telegram.org/bot{token}/sendMessage"
            r = requests.post(url, json={
                "chat_id": chat_id,
                "text": mensaje,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }, timeout=10)

            if not r.ok:
                print(f"❌ Telegram no enviado: HTTP {r.status_code} — {r.text[:500]}")
                return False

            print("✅ Telegram enviado correctamente")
            return True
        except Exception as e:
            print(f"❌ Telegram: {e}")
            return False


    def registrar(self, precio, precio_eur, caida_pct, puntuacion,
                  detalle, score_claude, recomendacion, importe, mejor_fisico=None):
        os.makedirs(self.cfg.get("csv_dir", CSV_DIR), exist_ok=True)
        with open(self.cfg["log_file"], "a", newline="", encoding="utf-8") as f:
            csv.writer(f, quoting=csv.QUOTE_ALL).writerow([
                datetime.now().strftime("%Y-%m-%d %H:%M"),
                round(precio, 2),
                round(precio_eur, 2) if precio_eur is not None else "",
                round(caida_pct, 2),
                puntuacion,
                round(detalle["rsi_diario"]["valor"], 1),
                round(detalle["rsi_semanal"]["valor"], 1) if detalle["rsi_semanal"]["valor"] else "",
                round(detalle["estocastico"]["k"], 1),
                round(detalle["estocastico"]["d"], 1),
                detalle["macd"]["pts"],
                detalle["bollinger"]["pts"],
                round(detalle["ema200"]["dist_pct"], 2),
                round(detalle["volumen"]["ratio"], 2),
                round(detalle["atr"]["ratio"], 2),
                detalle["soporte"]["pts"],
                detalle["dxy"]["pts"],
                score_claude,
                recomendacion,
                importe,
                False
            ])
        self.registrar_historico_fisico(mejor_fisico, precio_eur)

    # ──────────────────────────────────────────────────────
    # CHEQUEO PRINCIPAL
    # ──────────────────────────────────────────────────────
    def chequear(self):
        ahora = datetime.now().strftime("%H:%M")
        print(f"\n[{ahora}] 🔍 Chequeando precio del oro...")

        # 1. Datos
        df_d = self.obtener_datos_diarios()
        if df_d is None:
            return
        df_w = self.obtener_datos_semanales()
        dxy_precio, dxy_bajando = self.obtener_dxy()
        eurusd = self.obtener_tipo_cambio()

        # 2. Indicadores
        df_d = self.calcular_indicadores(df_d)
        if df_w is not None:
            df_w = self.calcular_indicadores(df_w)

        precio = float(df_d["Close"].iloc[-1])
        precio_ref = float(df_d["Close"].iloc[-self.cfg["ventana_caida"]]) \
            if len(df_d) > self.cfg["ventana_caida"] else float(df_d["Close"].iloc[0])
        caida_pct = (precio - precio_ref) / precio_ref * 100
        precio_eur = precio / eurusd if eurusd else None

        # 2.b Precios físicos 1 oz en tiendas. Complementa la decisión con DÓNDE comprar.
        ofertas_fisicas = self.obtener_precios_oro_fisico(precio_eur)
        mejor_fisico = self.resumir_mejor_oferta_oro_fisico(ofertas_fisicas)

        # Niveles dinámicos actualizados antes de calcular puntuación.
        soportes_dyn, resistencias_dyn = self.calcular_niveles_dinamicos(df_d, precio)
        self.cfg["soportes"] = soportes_dyn
        self.cfg["resistencias"] = resistencias_dyn

        # ── DASHBOARD COMPLETO (siempre visible) ──────────
        ultima    = df_d.iloc[-1]
        rsi_d     = float(ultima["rsi"])
        stoch_k   = float(ultima["stoch_k"])   if not pd.isna(ultima["stoch_k"])   else 50.0
        stoch_d   = float(ultima["stoch_d"])   if not pd.isna(ultima["stoch_d"])   else 50.0
        ema200    = float(ultima["ema200"])
        ema50     = float(ultima["ema50"])
        bb_lower  = float(ultima["bb_lower"])  if not pd.isna(ultima["bb_lower"])  else precio
        bb_upper  = float(ultima["bb_upper"])  if not pd.isna(ultima["bb_upper"])  else precio
        bb_mid    = float(ultima["bb_mid"])    if not pd.isna(ultima["bb_mid"])    else precio
        atr_val   = float(ultima["atr"])       if not pd.isna(ultima["atr"])       else 0.0
        atr_med   = float(ultima["atr_media"]) if not pd.isna(ultima["atr_media"]) else atr_val
        macd_val  = float(ultima["macd"])
        macd_sig  = float(ultima["macd_signal"])
        macd_hist = float(ultima["macd_hist"])
        vol_ratio_raw = float(ultima["vol_ratio"]) if not pd.isna(ultima["vol_ratio"]) else 1.0
        vol_ratio = min(vol_ratio_raw, float(self.cfg.get("vol_ratio_cap", 5.0)))
        atr_ratio = atr_val / atr_med if atr_med > 0 else 1.0

        dist_ema200 = (precio - ema200) / ema200 * 100
        dist_bb_low = (precio - bb_lower) / bb_lower * 100
        dist_bb_up  = (bb_upper - precio) / precio * 100

        rsi_w_val = None
        if df_w is not None and "rsi" in df_w.columns:
            rsi_w_val = float(df_w["rsi"].iloc[-1])

        soportes     = self.cfg["soportes"]
        resistencias = self.cfg["resistencias"]
        sop_cercano  = max([s for s in soportes     if s < precio], default=soportes[-1])
        res_cercano  = min([r for r in resistencias if r > precio], default=resistencias[-1])
        dist_sop     = (precio - sop_cercano)  / sop_cercano * 100
        dist_res     = (res_cercano - precio)  / precio      * 100

        # Puntuación parcial (siempre)
        puntuacion_parcial, detalle_parcial = self.calcular_puntuacion(df_d, df_w, dxy_bajando)
        barra_parcial = self._barra_puntuacion(puntuacion_parcial, 19)

        def sem(val, bueno_bajo):
            """Semáforo: bueno_bajo=True si valor bajo es buena señal (RSI, Estoc)."""
            if bueno_bajo:
                if val < 25: return "🟢🟢"
                if val < 40: return "🟢 "
                if val < 55: return "🟡 "
                if val < 70: return "🟠 "
                return "🔴 "
            else:
                if val > 75: return "🟢🟢"
                if val > 60: return "🟢 "
                if val > 45: return "🟡 "
                if val > 30: return "🟠 "
                return "🔴 "

        SEP  = "─" * 52
        SEP2 = "═" * 52

        print(f"\n{SEP2}")
        print(f"  🥇  XAUUSD DASHBOARD — {datetime.now().strftime('%d/%m/%Y %H:%M')}")
        print(SEP2)

        # Precio y caída
        caida_emoji = "🚨" if caida_pct <= -self.cfg["umbral_minimo"] else ("⚠️ " if caida_pct <= -1.5 else "✅ ")
        precio_eur_txt = f"{precio_eur:>7,.0f} €/oz" if precio_eur else "N/D €/oz"
        eurusd_txt = f"{eurusd:.4f}" if eurusd else "N/D"
        print(f"  💰  Precio ref.:     ${precio:>8,.0f} USD/oz  ({precio_eur_txt})")
        print(f"  📌  Fuente precio:   {self.cfg['ticker']} (futuros oro; aproximación para oro físico)")
        print(f"  📉  Caída {self.cfg['ventana_caida']}d:         {caida_pct:>+7.2f}%  {caida_emoji}")
        print(f"  💱  EURUSD:          {eurusd_txt}  (USD→EUR = dividir por EURUSD)")
        if mejor_fisico:
            prima = mejor_fisico.get("premium_pct")
            prima_txt = f"{prima:.2f}%" if prima is not None else "N/D"
            spread = mejor_fisico.get("spread_pct")
            spread_txt = f"{spread:.2f}%" if spread is not None else "N/D"
            alerta_prima = "⚠️ alta" if prima is not None and prima > self.cfg.get("prima_maxima_normal_pct", 9.0) else "OK"
            print(f"  🏪  Mejor físico:    {esc(mejor_fisico.get('site'))} | {esc(mejor_fisico.get('brand'))} | {mejor_fisico.get('sell_price'):,.2f} €")
            print(f"      Prima vs ref.:   {prima_txt} ({alerta_prima}) | Spread recompra: {spread_txt}")
            print(f"      Score físico:    {mejor_fisico.get('physical_score', 0)}/5 | Confianza: {esc(mejor_fisico.get('physical_confidence', 'N/D'))} | {mejor_fisico.get('status', '')}")
            print(f"      Consistencia:    {esc(mejor_fisico.get('consistency_detail', 'N/D'))}")
        elif self.cfg.get("scraping_tiendas_activo", True):
            print(f"  🏪  Mejor físico:    N/D — no se encontró precio fiable")
        print(SEP)

        # Indicadores de momentum
        print(f"  📊  MOMENTUM")
        print(SEP)
        print(f"  {sem(rsi_d, True)}  RSI diario  (14):  {rsi_d:>5.1f}   {'← 🔥 SOBREVENTA' if rsi_d < 30 else '← zona compra' if rsi_d < 45 else '← neutral' if rsi_d < 55 else '← sobrecompra'}")
        if rsi_w_val:
            print(f"  {sem(rsi_w_val, True)}  RSI semanal:       {rsi_w_val:>5.1f}   {'← 🔥 SOBREVENTA' if rsi_w_val < 35 else '← zona compra' if rsi_w_val < 48 else '← neutral' if rsi_w_val < 58 else '← sobrecompra'}")
        print(f"  {sem(stoch_k, True)}  Estocástico K:     {stoch_k:>5.1f}   {'← 🔥 SOBREVENTA' if stoch_k < 20 else '← zona compra' if stoch_k < 35 else '← neutral' if stoch_k < 65 else '← sobrecompra'}")
        print(f"  {'📈' if macd_val > macd_sig else '📉'}   MACD:              {macd_val:>+7.1f}   señal: {macd_sig:>+.1f}  hist: {macd_hist:>+.1f} {'⬆️' if macd_hist > 0 else '⬇️'}")
        vol_txt = f"{vol_ratio:.2f}x cap (raw {vol_ratio_raw:.2f}x)" if vol_ratio != vol_ratio_raw else f"{vol_ratio:.2f}x"
        print(f"  {'📦' if vol_ratio > 1.5 else '📭'}   Volumen relativo:  {vol_txt:>18}  {'← alto ⚠️' if vol_ratio > 2.0 else '← elevado' if vol_ratio > 1.3 else '← bajo (caída débil) ✅' if vol_ratio < 0.7 else '← normal'}")
        print(SEP)

        # Niveles técnicos
        print(f"  📐  NIVELES TÉCNICOS")
        print(SEP)
        print(f"  🟠   EMA  50D:       ${ema50:>8,.0f}   ({(precio-ema50)/ema50*100:>+.1f}% vs precio)")
        print(f"  🟠   EMA 200D:       ${ema200:>8,.0f}   ({dist_ema200:>+.1f}% vs precio)  {'← ¡ZONA ÓPTIMA! 🔥' if abs(dist_ema200) <= 2 else ''}")
        print(f"  〰️   BB inferior:    ${bb_lower:>8,.0f}   ({dist_bb_low:>+.1f}% vs precio)  {'← ¡TOCA BB! 🔥' if dist_bb_low <= 0.5 else ''}")
        print(f"  〰️   BB medio:       ${bb_mid:>8,.0f}")
        print(f"  〰️   BB superior:    ${bb_upper:>8,.0f}   ({dist_bb_up:>+.1f}% hasta BB up)")
        print(f"  💨   ATR (14):       ${atr_val:>8,.0f}/día  ({atr_ratio:.2f}x sobre media)  {'← alta volatilidad ✅' if atr_ratio >= 1.5 else ''}")
        print(SEP)

        # Soportes y resistencias
        print(f"  🏗️   SOPORTES / RESISTENCIAS")
        print(SEP)
        print(f"  📌   Niveles: {'dinámicos + respaldo manual' if self.cfg.get('usar_niveles_dinamicos', True) else 'manuales'}")
        print(f"  🔴   Resist. más cercana:  ${res_cercano:>7,}   ({dist_res:>+.1f}% arriba)")
        print(f"  🟢   Soporte más cercano:  ${sop_cercano:>7,}   ({dist_sop:>+.1f}% abajo)")

        # Todos los soportes con distancia
        for s in sorted(soportes, reverse=True)[:4]:
            d = (precio - s) / s * 100
            marca = " ← AQUÍ" if abs(d) < 1.5 else ""
            print(f"        S${s:>7,}  ({d:>+.1f}%){marca}")

        if dxy_precio:
            print(f"  💵   DXY:                  {dxy_precio:>7.2f}   ({'bajando ✅ favorable oro' if dxy_bajando else 'subiendo ⚠️ presiona oro'})")
        print(SEP)

        # Puntuación técnica
        print(f"  🏆  PUNTUACIÓN TÉCNICA")
        print(SEP)
        print(f"  {barra_parcial}")
        print(f"  Desglose indicadores:")
        iconos_d = {"rsi_diario":"📊","rsi_semanal":"📈","estocastico":"🎯",
                    "bollinger":"〰️ ","ema200":"📉","macd":"⚡",
                    "atr":"💨","volumen":"📦","soporte":"🏗️","dxy":"💵"}
        for k, v in detalle_parcial.items():
            icono = iconos_d.get(k, "• ")
            bar_i = "█" * min(v["pts"], 3) + "░" * max(0, 3 - v["pts"])
            pts_c = "\033[92m" if v["pts"] >= 2 else "\033[93m" if v["pts"] == 1 else "\033[90m"
            rst   = "\033[0m"
            print(f"    {icono} [{bar_i}] {pts_c}{v['pts']}pt{rst}  {v['txt']}")
        print(SEP)

        # Resumen de acción
        print(f"  🎯  QUÉ HACER AHORA")
        print(SEP)
        if caida_pct <= -self.cfg["umbral_minimo"] and puntuacion_parcial >= 10:
            print(f"  ✅✅ SEÑAL ACTIVA — puntuación alta ({puntuacion_parcial}/19) → considerar 1 oz")
        elif caida_pct <= -self.cfg["umbral_minimo"] and puntuacion_parcial >= 7:
            print(f"  🟡  Caída detectada con puntuación media ({puntuacion_parcial}/19) → compra DCA moderada")
        elif caida_pct <= -self.cfg["umbral_minimo"]:
            print(f"  🟠  Caída detectada pero puntuación baja ({puntuacion_parcial}/19) → esperar")
        elif puntuacion_parcial >= 10:
            print(f"  ⏳  Técnicamente fuerte ({puntuacion_parcial}/19) pero falta caída >{self.cfg['umbral_minimo']}%")
        else:
            print(f"  ⏳  Sin señal — puntuación {puntuacion_parcial}/19, caída {caida_pct:+.2f}%")

        # Qué falta para señal
        necesita = []
        if caida_pct > -self.cfg["umbral_minimo"]:
            necesita.append(f"caída >{self.cfg['umbral_minimo']}% en {self.cfg['ventana_caida']}d (ahora {caida_pct:+.2f}%)")
        if detalle_parcial["rsi_diario"]["pts"] == 0:
            necesita.append(f"RSI <45 (ahora {rsi_d:.1f})")
        if detalle_parcial["estocastico"]["pts"] == 0:
            necesita.append(f"Estocástico <20 (ahora {stoch_k:.1f})")
        if detalle_parcial["bollinger"]["pts"] == 0:
            necesita.append(f"precio cerca BB inferior ${bb_lower:.0f} (dist {dist_bb_low:+.1f}%)")
        if detalle_parcial["ema200"]["pts"] <= 1:
            necesita.append(f"precio más cerca EMA200 ${ema200:.0f} ({dist_ema200:+.1f}%)")
        if necesita:
            print(f"  Falta para señal:")
            for n in necesita[:4]:
                print(f"    → {n}")

        importe_est, dec_est = self.decidir_importe(puntuacion_parcial)
        accion_previa = self.decidir_accion_lingote_1oz(puntuacion_parcial, mejor_fisico)
        if self.cfg.get("modo_lingote_1oz", True):
            print(f"  Acción física estimada → {accion_previa.get('accion')} | convicción {accion_previa.get('conviccion')}")
            if accion_previa.get("coste_estimado", 0) > 0:
                print(f"  Coste estimado → {accion_previa.get('coste_estimado'):,.2f}€")
            print(f"  Nota → {accion_previa.get('detalle')}")
        elif importe_est > 0:
            print(f"  Si caída se activa → importe estimado: {importe_est}€ ({dec_est})")
        print(f"{SEP2}\n")

        # 3. ¿Hay caída mínima?
        if caida_pct > -self.cfg["umbral_minimo"]:
            return

        # 4. Puntuación
        puntuacion, detalle = self.calcular_puntuacion(df_d, df_w, dxy_bajando)
        importe, decision   = self.decidir_importe(puntuacion)

        print(f"    🏆 Puntuación: {puntuacion}/19 — {esc(decision)}")
        print(f"    💶 Importe sugerido: {importe}€")

        # 5. Si puntuación < 4, no vale la pena alertar
        if puntuacion < 4:
            print(f"    ⏳ Puntuación baja ({puntuacion}/19) — sin alerta")
            return

        # 6. Evitar duplicados
        clave = f"{datetime.now().strftime('%Y-%m-%d')}_{puntuacion//3}"
        if clave in self.ultima_alerta:
            print(f"    ⏭️ Alerta similar ya enviada hoy")
            return
        self.ultima_alerta[clave] = True

        # 7. Análisis Claude
        print(f"    🤖 Consultando a Claude...")
        analisis_claude = self.analizar_con_claude(
            precio, caida_pct, puntuacion, detalle, dxy_precio
        )

        # 8. Formatear y enviar
        mensaje, importe_final = self.formatear_mensaje(
            precio, precio_eur, caida_pct, puntuacion,
            detalle, importe, decision, analisis_claude, ofertas_fisicas
        )
        telegram_ok = self.enviar_telegram(mensaje)

        # 9. Registrar
        self.registrar(
            precio, precio_eur, caida_pct, puntuacion, detalle,
            analisis_claude.get("ajuste_importe", 0),
            decision, importe_final,
            mejor_fisico
        )
        estado_alerta = "enviada" if telegram_ok else "NO enviada"
        print(f"    📱 Alerta {estado_alerta} | {esc(decision)} | {importe_final}€")

    # ──────────────────────────────────────────────────────
    # REPORTE SEMANAL
    # ──────────────────────────────────────────────────────
    def reporte_semanal(self):
        try:
            df = pd.read_csv(self.cfg["log_file"])
            if df.empty:
                return
            msg = f"""
📊 <b>RESUMEN SEMANAL DCA ORO</b>
📅 {datetime.now().strftime('%d/%m/%Y')}

• Alertas: {len(df)}
• Puntuación media: {df['puntuacion'].mean():.1f}/19
• Precio medio alerta: {df['precio_eur'].mean():.0f} €/oz
• Mejor entrada: {df['precio_eur'].min():.0f} €/oz
• Compras realizadas: {df['comprado'].sum()}

🔗 <a href="https://www.tradingview.com/chart/?symbol=TVC:GOLD">TradingView XAUUSD</a>
"""
            self.enviar_telegram(msg.strip())
        except Exception as e:
            print(f"❌ Reporte semanal: {e}")

    # ──────────────────────────────────────────────────────
    # INICIO
    # ──────────────────────────────────────────────────────
    def iniciar(self):
        self.chequear()
        schedule.every(self.cfg["frecuencia_min"]).minutes.do(self.chequear)
        schedule.every().monday.at("09:00").do(self.reporte_semanal)
        print(f"\n⏰ Scheduler activo — Ctrl+C para detener")
        while True:
            schedule.run_pending()
            time.sleep(60)


# ══════════════════════════════════════════════════════════
# PUNTO DE ENTRADA
# ══════════════════════════════════════════════════════════
if __name__ == "__main__":
    monitor = GoldDCAMonitorV2(CONFIG)
    monitor.iniciar()
