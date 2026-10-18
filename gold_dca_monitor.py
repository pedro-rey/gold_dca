"""
Sistema DCA Oro v6.4 — Monitor con sistema de puntuación de 10 indicadores
=========================================================================
Cambios v7.0:
  - "producto": "monedas" (por defecto) | "lingotes" | "ambos". Monedas bullion 1 oz: Krugerrand, Maple Leaf,
    Filarmónica, Britannia, Canguro, American Eagle y Buffalo (opcional FNMT y Libertad). Excluye proof,
    coloreadas, ediciones, tubos y lotes. Cada tienda tiene "url_monedas". Histórico de primas separado.

Cambios v6.9:
  - Coste TOTAL de compra: precio web + recargo por forma de pago + envío (o recogida en Madrid).
    Datos de envío/pago de cada tienda comprobados en sus webs; "forma_pago" y "entrega" en CONFIG.
    Las tiendas que no admiten tu forma de pago (p.ej. tarjeta en Degussa) quedan fuera del ranking.

Cambios v6.8:
  - 6 tiendas nuevas: The Gold House, La Dobla, CMC Metales, Dracma Metales, Oro Express, Inversoro
  - Marcas LBMA añadidas: Argor-Heraeus, Heraeus, Umicore, Metalor; excluye segunda mano/ediciones/monedas
  - Coste real = precio + envío conocido (envio_eur / envio_gratis_desde / recogida por tienda)
  - Dashboard: ranking de tiendas y lista de tiendas sin precio válido
  - --tiendas / /tiendas: diagnóstico por tienda. Degussa y CIODE con URL nueva; Oro Express e
    Inversoro desactivadas (HTTP 403). Campo "activa": False para apagar una tienda sin borrarla

Cambios v6.7:
  - Modo DCA con ventana (por defecto): cupo mensual que se compra sí o sí; la señal solo elige el día.
    Aviso "TOCA LA COMPRA DEL MES" desde el día límite si no ha habido señal. Extras solo con score ≥14.
  - Volumen desactivado: el dato intradía de GC=F en yfinance no es fiable (visto en el registro real)

Cambios v6.6:
  - Telegram solo avisa cuando hay que COMPRAR (o Claude veta una compra); el resto va al log
  - Comandos desde el móvil: /compra /cartera /estado /chequear /borrar /ayuda
    (solo obedece a tu chat_id y descarta órdenes de más de 15 min)

Cambios v6.5:
  - Cartera real: python gold_dca_monitor.py --compra 1 3967.06 Andorrano "C Hafner"
                  python gold_dca_monitor.py --cartera
  - Límites: máx. onzas/mes, máx. onzas total, presupuesto total, días mínimos entre compras
  - Alerta de prima barata (percentil vs últimos 30 días), independiente del técnico
  - No chequea con el mercado de futuros cerrado; aviso tras fallos seguidos; "sigo vivo" diario
  - Duplicados persistentes en disco: solo alerta cuando cambia la acción del día
  - python gold_dca_monitor.py --una-vez  (un chequeo y salir, útil para launchd/cron)

Cambios v6.4:
  - Histórico físico se guarda en CADA chequeo (la confirmación multiejecución ya funciona)
  - Dos precios en una ficha de producto ya no se interpretan como venta/recompra
    (suelen ser precios por tramos o precio tachado); solo filas de tabla
  - Soportes dinámicos en variable aparte: ya no sobrescriben los manuales de CONFIG
  - Volumen y MACD: solo puntúan señales de agotamiento bajista
  - EMA200 con 3 años de histórico; caída de N días corregida (antes eran N-1)
  - Claude puede vetar (confirmacion=false) o recortar onzas; si falla, no confirma
  - Rango de precio físico válido relativo a la referencia (±25%)
  - Reporte semanal: solo últimos 7 días
  - calcular_puntuacion reutilizable por el analizador (backtest del score real)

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
import yfinance as yf
import pandas as pd
import time
import json
import csv
import os
import re
import requests
from bs4 import BeautifulSoup
from datetime import datetime, timedelta

try:
    import anthropic
except ImportError:  # permite importar el módulo desde el analizador sin anthropic
    anthropic = None

try:
    import schedule
except ImportError:
    schedule = None

try:
    from zoneinfo import ZoneInfo
except ImportError:  # Python < 3.9
    ZoneInfo = None


def esc(value):
    """Texto plano para consola (sin escapar HTML)."""
    return "" if value is None else str(value)

CSV_DIR = "csv"

def csv_path(filename):
    return os.path.join(CSV_DIR, filename)

# ══════════════════════════════════════════════════════════
# PERFILES DE PRODUCTO: cómo reconocer una moneda o un lingote de 1 oz
# ══════════════════════════════════════════════════════════
MONEDAS_1OZ = {
    # clave: (nombre, patrones en minúsculas, prioridad a igualdad de precio — menor = más líquida)
    "krugerrand":  ("Krugerrand", ["krugerrand", "krügerrand", "kruggerand"], 1),
    "maple":       ("Maple Leaf", ["maple"], 2),
    "filarmonica": ("Filarmónica", ["filarm", "philharm", "wiener"], 3),
    "britannia":   ("Britannia", ["britannia"], 4),
    "canguro":     ("Canguro", ["canguro", "kangaroo", "nugget"], 5),
    "eagle":       ("American Eagle", ["american eagle", "águila americana", "aguila americana"], 6),
    "buffalo":     ("American Buffalo", ["buffalo", "búfalo", "bufalo"], 7),
    "fnmt":        ("FNMT España", ["fnmt", "1,5 euros", "1.5 euros", "oso pardo", "águila imperial",
                                    "aguila imperial", "caballo cartujano", "cerdo ibérico", "lince ibérico"], 8),
    "libertad":    ("Libertad", ["libertad"], 9),
}
EXCLUIR_MONEDAS = [
    "proof", "prueba", "colorea", "coloread", "color ", "privy", "lunar", "edición especial", "edicion especial",
    "regalo", "gift", "lingote", "tubo", "lote", "pack", "monster", "réplica", "replica", "chapad", "bañad",
    "alto relieve", "high relief", "envejecid", "antiqued", "colección", "coleccion", "segunda mano",
]
PRIORIDAD_LINGOTES = {
    "Valcambi": 1, "PAMP Suisse": 2, "Argor-Heraeus": 3, "Heraeus": 4,
    "C Hafner": 5, "Umicore": 6, "Metalor": 7, "Degussa": 8, "SEMPSA": 9,
}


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
    "usar_volumen": False,   # el volumen intradía de GC=F en yfinance no es fiable (ver registro real)

    # Tiendas físicas / online para comparar oro físico 1 oz.
    # Se usa como complemento: ayuda a decidir DÓNDE comprar, no solo CUÁNDO.
    "scraping_tiendas_activo": True,
    "prima_maxima_normal_pct": 7.5,
    "prima_reducir_pct": 9.0,
    "prima_minima_retail_pct": -1.5,  # vs GC=F (futuro, cotiza sobre spot): monedas baratas salen a ~-0,5%; una recompra saldría a -2/-5%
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
    "physical_consistency_premium_min_pct": -1.5,
    "physical_consistency_premium_max_pct": 12.0,
    "physical_require_consistency_for_action": True,
    "physical_consistency_window_h": 72,   # solo cuentan ejecuciones de las últimas N horas
    # Rango absoluto de respaldo (solo si no hay referencia). Con referencia se usa ±precio_fisico_rango_pct.
    "precio_fisico_min": 3000,
    "precio_fisico_max": 7000,
    "precio_fisico_rango_pct": 25.0,
    "spread_verificado_max_pct": 7.0,
    "prima_excelente_pct": 5.0,
    # ── COSTE TOTAL DE COMPRA ──
    # Precio web → + recargo de la forma de pago → + envío (o 0 si recoges en Madrid) = lo que pagas.
    # El oro de inversión (lingote ≥995‰) está exento de IVA: los precios web no llevan IVA encima.
    # ── QUÉ COMPRAR ──
    # "monedas": monedas bullion de 1 oz · "lingotes": lingotes de 1 oz · "ambos": compara las dos cosas
    "producto": "monedas",
    # Monedas que se aceptan (las más líquidas y con menor prima). Disponibles además: "fnmt" (Toro,
    # Caballo, Oso Pardo, Águila Imperial… de la FNMT) y "libertad" (México), con primas más altas.
    "monedas_aceptadas": ["krugerrand", "maple", "filarmonica", "britannia", "canguro", "eagle", "buffalo"],
    "forma_pago": "transferencia",   # transferencia | tarjeta | paypal | bizum (la más barata suele ser transferencia)
    "entrega":    "envio",           # envio: a domicilio · recogida: recoges en Madrid si la tienda lo permite
    #
    # Por tienda (comprobado en sus webs el 26/09/2026 — revísalo antes de comprar):
    #   envio_eur: envío asegurado para un pedido de ~4.000 € (None = no publicado, no se suma)
    #   envio_gratis_desde: importe a partir del cual el envío es gratis
    #   recogida: dirección de recogida en Madrid (None = no hay)
    #   recargos_pago_pct: recargo por forma de pago (lo que no aparece = 0 % / no indicado)
    #   pago_nota: restricciones que conviene saber
    #   url: catálogo de lingotes · url_monedas: catálogo de monedas (texto o lista de páginas)
    "tiendas_oro": [
        {"site": "Andorrano", "url": "https://www.andorrano-joyeria.com/precio-del-oro",
         "url_monedas": "https://www.andorrano-joyeria.com/tienda/monedas-de-oro",
         "envio_eur": 15, "recogida": "Madrid, C/ Núñez de Balboa 114",
         "recargos_pago_pct": {"paypal": 4.0}},
        {"site": "Tu Oro Vale Más", "url": "https://www.tuorovalemas.com/lingotes-de-oro/",
         "url_monedas": "https://www.tuorovalemas.com/monedas-de-oro/",
         "envio_eur": None, "recogida": "Madrid, C/ Velázquez 122",
         "pago_nota": "envío se calcula en el carrito"},
        # Degussa: shop.degussa-mp.es redirige aquí; vende lingote de marca propia "Degussa"
        {"site": "Degussa", "url": "https://degussa.com/es-es/lingotes-de-oro/",
         "url_monedas": "https://degussa.com/es-es/monedas-de-oro/",
         "envio_eur": 15, "recogida": "Madrid (sucursal Degussa)",
         "solo_formas_pago": ["transferencia"], "pago_nota": "solo transferencia por adelantado"},
        # CIODE: la URL anterior era un artículo del blog, no el catálogo
        {"site": "CIODE", "url": "https://ciode.es/comprar/lingotes-de-oro/",
         "url_monedas": "https://ciode.es/comprar/monedas-de-oro/1-onza-oro/",
         "envio_eur": 12, "recogida": "Madrid (oficina, con cita)",
         "recargos_pago_pct": {"paypal": 1.8, "tarjeta": 0.8, "bitcoin": 2.0}},
        # ── Añadidas v6.8 ──
        {"site": "The Gold House", "url": "https://www.thegoldhouse.es/3-lingotes-oro",
         "url_monedas": "https://www.thegoldhouse.es/5-monedas-oro",
         "envio_eur": None, "envio_gratis_desde": 3000, "recogida": "Madrid, C/ Alcalá 337"},
        {"site": "La Dobla", "url": "https://ladoblabullion.com/categoria-producto/todo/lingotes-de-oro/",
         "url_monedas": "https://ladoblabullion.com/categoria-producto/todo/monedas-de-oro/monedas-de-oro-de-inversion/",
         "envio_eur": 19.95, "recogida": None, "pago_nota": "preparación 72 h; recogida solo en Vigo"},
        {"site": "CMC Metales", "url": "https://www.metalesdeinversioncmc.com/product-category/lingotes-de-oro/",
         "url_monedas": ["https://www.metalesdeinversioncmc.com/product-category/monedas-de-oro/", "https://www.metalesdeinversioncmc.com/product-category/monedas-de-oro/page/2/", "https://www.metalesdeinversioncmc.com/product-category/monedas-de-oro/page/3/"],
         "envio_eur": None, "recogida": "Madrid, C/ Caléndula 93 (con cita)",
         "pago_nota": "envío no publicado: se ve en el carrito"},
        {"site": "Dracma Metales", "url": "https://www.dracmametales.com/lingotes-de-oro",
         "url_monedas": "https://www.dracmametales.com/monedas-de-oro",
         "envio_eur": 15, "recogida": None,
         "solo_formas_pago": ["transferencia"], "pago_nota": "tarjeta solo < 2.000 €: 1 oz por transferencia"},
        # activa=False: responden HTTP 403 a peticiones automáticas (26/09/2026). Consúltalas a mano.
        {"site": "Oro Express", "url": "https://oro-express.es/comprar-lingotes/oro/1-onza/",
         "envio_eur": None, "recogida": "Madrid, C/ Fuente del Berro 20", "activa": False},
        {"site": "Inversoro", "url": "https://www.inversoro.es/lingotes-de-oro/lingotes-1oz-oro/",
         "envio_eur": None, "activa": False},
    ],
    "pausa_entre_peticiones_s": 0.5,   # cortesía con las webs: 10 tiendas cada hora
    "marcas_lingote_1oz": [
        "valcambi", "pamp", "pamp suisse", "sempsa", "c hafner", "c.hafner", "hafner",
        "argor", "heraeus", "umicore", "metalor", "degussa",
    ],
    "excluir_productos_oro": [
        "combibar", "combi bar", "combi-bar", "divisible", "fraccionable",
        "fraccionado", "gift", "regalo", "edición especial", "edicion especial",
        "segunda mano", "usado", "lunar", "dragon", "dragón", "oro verde", "moneda",
    ],

    # Ventana de caída (días)
    "ventana_caida":     5,

    # Claude
    "claude_model":      os.getenv("CLAUDE_MODEL_ORO", "claude-sonnet-4-5"),
    "claude_puede_vetar": True,   # confirmacion=false → no comprar, revisar manualmente
    # Contexto macro estable que quieras dar a Claude (actualízalo tú; evita fechas "de hoy").
    "ath_usd":           5595,
    "ath_fecha":         "29/01/2026",

    # Ticker oro
    "ticker":            "GC=F",

    # Log CSV
    "log_file":          csv_path("registro_dca_oro_v2.csv"),
    # Una fila por día de mercado (la del último chequeo), haya o no caída/alerta. Sirve para medir
    # con datos reales si el score elige mejores días que comprar cualquier día.
    "registro_diario_file": csv_path("registro_diario_oro.csv"),

    # Frecuencia de chequeo (minutos)
    "frecuencia_min":    60,

    # ── MODO DCA CON VENTANA (recomendado por el backtest) ──
    # Cada mes se compra el cupo SÍ o SÍ: el primer día con señal (caída + score) o, si no llega,
    # a partir del día límite. Compras extra solo con score muy alto y dentro de los límites.
    "dca_ventana_activo":  True,
    "dca_onzas_mes":       1,     # cupo mensual (1 oz ≈ 3.800-4.000 €)
    "dca_dia_limite":      25,    # sin señal, desde este día se avisa de que toca comprar
    "dca_score_extra":     14,    # con el cupo cubierto, solo compra extra con score ≥ esto

    # ── CARTERA Y LÍMITES (ajústalos a tu plan; None = sin límite) ──
    "compras_file":            csv_path("compras_oro.csv"),
    "max_onzas_mes":           2,      # nunca más de X oz en el mes natural
    "max_onzas_total":         None,   # tope de onzas acumuladas
    "presupuesto_total_eur":   None,   # tope de euros invertidos en total
    "dias_min_entre_compras":  7,      # tras una compra, esperar al menos N días
    "spread_recompra_estimado_pct": 1.5,  # para valorar la cartera a precio de recompra

    # ── PRIMA BARATA (alerta independiente del técnico) ──
    "alerta_prima_barata":          True,
    "reverificar_mejor_oferta":     True,  # reabre la página de la mejor oferta antes de avisar
    "prima_barata_percentil":       10,   # mejor prima actual en el 10% más bajo…
    "prima_barata_ventana_dias":    30,   # …de los últimos 30 días
    "prima_barata_min_ejecuciones": 24,   # histórico mínimo antes de opinar

    # ── SALUD Y HORARIO ──
    "respetar_horario_mercado": True,     # no chequear con GC cerrado (finde, pausa diaria)
    "fallos_para_aviso":        3,        # aviso Telegram tras N fallos seguidos
    "heartbeat_hora":           "09:05",
    "telegram_al_arrancar":     True,
    "alertar_solo_compras":     True,     # Telegram solo si la acción es comprar (o un veto de Claude)
    "telegram_comandos":        True,     # /compra /cartera /estado /borrar /chequear desde el móvil     # mensaje al arrancar: confirma que Telegram funciona  # mensaje diario "sigo vivo" (None = desactivado)
    "estado_file":              csv_path("estado_monitor.json"),

    # Debug: True = no envía alertas, solo imprime
    "debug":             os.getenv("GOLD_DCA_DEBUG", "false").lower() == "true",
}

# ══════════════════════════════════════════════════════════
# CLASE PRINCIPAL
# ══════════════════════════════════════════════════════════
class GoldDCAMonitorV2:

    def __init__(self, config, verbose=True):
        self.cfg = config
        self._ajustar_ficheros_por_producto()
        # Niveles en uso en esta ejecución. Los de CONFIG quedan intactos como respaldo manual.
        self.soportes_actuales = list(config.get("soportes", []))
        self.resistencias_actuales = list(config.get("resistencias", []))
        os.makedirs(self.cfg.get("csv_dir", CSV_DIR), exist_ok=True)
        api_key = config.get("anthropic_api_key")
        self.client = anthropic.Anthropic(api_key=api_key) if (api_key and anthropic) else None
        self.ultima_alerta = {}
        self.fallos = {}
        self.ultimo_estado = None
        self._cartera_actual = None
        self._ofertas_actuales = []
        self._verbose = verbose
        self._init_log()
        self.estado = self._cargar_estado()
        self.fallos = self.estado.setdefault("fallos", {})  # persiste entre reinicios / --una-vez
        self.ultimo_estado = self.estado.get("ultimo_estado")
        if verbose:
            print("✅ Monitor DCA Oro v7.0 iniciado")
            print(f"   Chequeo cada {config['frecuencia_min']} min")
            print(f"   Umbral mínimo de caída: {config['umbral_minimo']}%")
            print(f"   Producto: {config.get('producto', 'lingotes')} 1 oz\n")

    def _ajustar_ficheros_por_producto(self):
        """Histórico/debug de primas separados por producto: mezclar monedas y lingotes falsearía
        la confirmación multiejecución y el percentil de prima."""
        prod = self.cfg.get("producto", "lingotes")
        if prod == "lingotes":
            return
        for key in ("physical_history_file", "physical_debug_file"):
            path = self.cfg.get(key)
            if path and not path.endswith(f"_{prod}.csv"):
                self.cfg[key] = path[:-4] + f"_{prod}.csv" if path.endswith(".csv") else path + f"_{prod}"

    @classmethod
    def solo_calculo(cls, config):
        """Instancia sin efectos secundarios (sin CSV, sin API). La usa el analizador para el backtest."""
        obj = cls.__new__(cls)
        obj.cfg = config
        obj.soportes_actuales = list(config.get("soportes", []))
        obj.resistencias_actuales = list(config.get("resistencias", []))
        obj.client = None
        obj.ultima_alerta = {}
        obj.fallos = {}
        obj.ultimo_estado = None
        obj._cartera_actual = None
        obj._ofertas_actuales = []
        obj.estado = {"alertas": {}}
        return obj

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
            if getattr(self, "_verbose", True):
                print(f"📋 Log creado: {self.cfg['log_file']}")

    # ──────────────────────────────────────────────────────
    # DATOS
    # ──────────────────────────────────────────────────────
    def obtener_datos_diarios(self):
        try:
            df = yf.Ticker(self.cfg["ticker"]).history(period="3y", interval="1d")  # EMA200 necesita >>200 velas para estabilizarse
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

        soportes = [int(x) for x in local_lows[local_lows < precio].round(0).unique()]
        resistencias = [int(x) for x in local_highs[local_highs > precio].round(0).unique()]

        # Añadimos niveles manuales (CONFIG, nunca modificados) como respaldo, priorizando cercanía.
        soportes += [s for s in self.cfg.get("soportes", []) if s < precio]
        resistencias += [r for r in self.cfg.get("resistencias", []) if r > precio]

        # Máx. 5 niveles: con demasiados, casi siempre hay uno "cerca" y el punto de soporte se infla.
        soportes = sorted(set(soportes), key=lambda x: abs(precio - x))[:5]
        resistencias = sorted(set(resistencias), key=lambda x: abs(precio - x))[:5]

        soportes = sorted(soportes, reverse=True) or self.cfg.get("soportes", [])
        resistencias = sorted(resistencias) or self.cfg.get("resistencias", [])
        return soportes, resistencias


    # ──────────────────────────────────────────────────────
    # PRECIOS FÍSICOS 1 OZ — SCRAPER DE TIENDAS v5
    # ──────────────────────────────────────────────────────
    def _normalizar_texto(self, text):
        return re.sub(r"\s+", " ", str(text or "").replace("\xa0", " ")).strip()

    def _euro_to_float(self, value):
        """Convierte '4.240,49 €', '€4.240,49', '€3.931' o '3.931 €' a float."""
        if value is None:
            return None
        value = self._normalizar_texto(value).replace("€", "").strip()
        match = re.search(r"\d{1,3}(?:\.\d{3})+,\d{2}|\d{4,5},\d{2}|\d{1,3}(?:\.\d{3})+|\d{4,5}", value)
        if not match:
            return None
        return float(match.group(0).replace(".", "").replace(",", "."))

    def _precio_fisico_valido(self, price):
        """Rango relativo a la referencia si la hay (±precio_fisico_rango_pct); si no, rango absoluto de CONFIG."""
        if price is None:
            return False
        ref = getattr(self, "_precio_ref_fisico", None)
        if ref:
            rango = float(self.cfg.get("precio_fisico_rango_pct", 25.0)) / 100
            return ref * (1 - rango) <= price <= ref * (1 + rango)
        return self.cfg.get("precio_fisico_min", 3000) <= price <= self.cfg.get("precio_fisico_max", 7000)

    def _extraer_precios_fisicos(self, text):
        # Con decimales y € detrás (formato ES), o € delante / sin decimales ("desde €3.931").
        # Los precios sin decimales solo se aceptan pegados al símbolo €; el rango ±25% filtra el resto.
        raw_prices = re.findall(
            r"\d{1,3}(?:\.\d{3})*,\d{2}\s*€|\d{4,5},\d{2}\s*€"
            r"|€\s?\d{1,3}(?:\.\d{3})+(?:,\d{2})?|€\s?\d{4,5}(?:,\d{2})?"
            r"|\d{1,3}(?:\.\d{3})+\s*€",
            text or "",
            )
        prices = []
        for raw in raw_prices:
            price = self._euro_to_float(raw)
            if self._precio_fisico_valido(price):
                prices.append(price)
        return sorted(set(prices))
    def _tipo_actual(self):
        """'moneda' o 'lingote' según lo que se esté buscando en este momento."""
        t = getattr(self, "_perfil_actual", None)
        if t:
            return t
        return "moneda" if self.cfg.get("producto", "lingotes") == "monedas" else "lingote"

    def _tipos_a_buscar(self):
        prod = self.cfg.get("producto", "lingotes")
        return {"monedas": ["moneda"], "lingotes": ["lingote"], "ambos": ["moneda", "lingote"]}.get(prod, ["lingote"])

    @staticmethod
    def _urls_tienda(tienda, tipo):
        u = tienda.get("url_monedas") if tipo == "moneda" else tienda.get("url")
        if not u:
            return []
        return list(u) if isinstance(u, (list, tuple)) else [u]

    def _detectar_moneda(self, text):
        t = (text or "").lower()
        for clave in self.cfg.get("monedas_aceptadas", list(MONEDAS_1OZ)):
            nombre, patrones, _ = MONEDAS_1OZ.get(clave, (None, [], 99))
            if any(pt in t for pt in patrones):
                return nombre
        return None

    def _detectar_marca_lingote(self, text):
        """Marca (lingote) o nombre de la moneda, según el producto que se esté buscando."""
        if self._tipo_actual() == "moneda":
            return self._detectar_moneda(text)
        t = (text or "").lower()

        if "valcambi" in t:
            return "Valcambi"

        if "pamp" in t:
            return "PAMP Suisse"

        if "sempsa" in t:
            return "SEMPSA"

        if "hafner" in t or "c hafner" in t or "c.hafner" in t:
            return "C Hafner"

        if "argor" in t:
            return "Argor-Heraeus"

        if "heraeus" in t:
            return "Heraeus"

        if "umicore" in t:
            return "Umicore"

        if "metalor" in t:
            return "Metalor"

        if "degussa" in t:
            return "Degussa"

        return None


    # Textos que indican que el producto no se puede comprar ahora. "No disponible" va antes que
    # cualquier "disponible" suelto, así que no confunde fichas con stock.
    PATRONES_SIN_STOCK = [
        r"\bno disponible\b", r"\bagotad[oa]s?\b", r"\bsin stock\b", r"\bfuera de stock\b",
        r"\bsin existencias\b", r"\bout of stock\b", r"\bsold out\b", r"\bnot available\b",
        r"\bproducto no disponible\b", r"\bnot in stock\b",
    ]

    def _detectar_sin_stock(self, text):
        """True si el texto del bloque dice que el producto está agotado / no disponible."""
        t = self._normalizar_texto(text).lower()
        return any(re.search(p, t) for p in self.PATRONES_SIN_STOCK)

    def _disponibilidad_json_ld(self, soup):
        """Lee schema.org availability del JSON-LD. True = en stock, False = agotado, None = no indicado."""
        valores = []
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(script.string or "")
            except Exception:
                continue
            stack = [data]
            while stack:
                obj = stack.pop()
                if isinstance(obj, dict):
                    av = obj.get("availability")
                    if isinstance(av, str):
                        valores.append(av.rsplit("/", 1)[-1].lower())
                    stack.extend(v for v in obj.values() if isinstance(v, (dict, list)))
                elif isinstance(obj, list):
                    stack.extend(obj)
        if not valores:
            return None
        en_stock = {"instock", "limitedavailability", "onlineonly", "instoreonly"}
        return any(v in en_stock for v in valores)

    def _producto_excluido_oro(self, text):
        t = (text or "").lower()
        lista = EXCLUIR_MONEDAS if self._tipo_actual() == "moneda" else self.cfg.get("excluir_productos_oro", [])
        return any(term in t for term in lista)

    def _es_lingote_1oz_objetivo(self, text):
        t = (text or "").lower()
        has_gold = "oro" in t or "gold" in t
        has_brand = self._detectar_marca_lingote(text) is not None
        has_oz = any(x in t for x in [
            "1 oz", "1oz", "1 onza", "una onza", "31,1", "31.1", "31,10", "31.10", "31,1035"
        ])
        # Tamaños que NO son 1 oz. Con regex y límites de número para no confundir "31,10 g"/"31.10gr"
        # (que SÍ es 1 oz) con un lingote de 10 g.
        bad_size = bool(re.search(
            r"(?<![\d.,/])(?:1|2|2[.,]5|5|10|20|50|100|250|500)\s?(?:g|gr|grs|gramos)\b"
            r"|\b1\s?/\s?(?:2|4|10|20)\s?(?:oz|onza)"
            r"|(?<![\d.,])1\s?kg\b|kilogramo|\b(?:2|5|10)\s?(?:oz|onzas)\b",
            t,
        ))
        return has_gold and has_brand and has_oz and not bad_size and not self._producto_excluido_oro(text)

    def _extraer_nombre_producto_oro(self, text):
        clean = self._normalizar_texto(text)
        parts = re.split(r"\||\n|  +", clean)
        for part in parts:
            p = part.strip()
            lower = p.lower()
            if self._detectar_marca_lingote(p) or any(b in lower for b in self.cfg.get("marcas_lingote_1oz", [])):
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
            # WooCommerce / genéricos
            "li.product", "article.product", "div.product", "div.product-small",
            "div.product-grid-item", "div.card", "div.woocommerce ul.products li",
            # PrestaShop (1.6 y 1.7+), Magento, Shopify y otros
            "article.product-miniature", "div.product-miniature", "div.product-container",
            "li.ajax_block_product", "li.product-item", "div.product-item-info", "div.product-item",
            "div.product-card", "div.grid-product", "div.item-product", "div.producto",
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

        # 2.b) Último recurso: si ninguna tarjeta encaja con "lingote 1 oz", busca elementos pequeños
        #      que contengan marca + 1 oz + precio (webs con maquetación propia).
        if not any(self._es_lingote_1oz_objetivo(b["text"]) for b in blocks if b["method"] == "product_card"):
            for node in soup.find_all(["li", "article", "div", "tr"]):
                text = self._normalizar_texto(node.get_text(" ", strip=True))
                if 30 <= len(text) <= 400 and "€" in text and self._es_lingote_1oz_objetivo(text):
                    link = node.find("a", href=True)
                    blocks.append({"text": text, "method": "fallback",
                                   "url": self._url_absoluta(link.get("href"), base_url) if link else base_url})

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
        if len(prices) == 2 and method == "table_row":
            # Solo una fila de tabla (p.ej. "Lingote 1 oz | compra | venta") permite leer dos precios como venta/recompra.
            buyback = min(prices)
            sell = max(prices)
            spread_pct = (sell - buyback) / sell * 100
            if spread_pct <= self.cfg.get("spread_verificado_max_pct", 7.0):
                return sell, buyback, "OK compra/recompra verificada (fila de tabla)", "HIGH"
            # Muy importante: no convertir precio genérico de compro-oro en spread real de lingote LBMA.
            return sell, None, f"OK venta; recompra descartada por spread genérico probable ({spread_pct:.2f}%)", "MEDIUM"
        # En fichas/tarjetas/JSON-LD, varios precios suelen ser tramos por cantidad (1-4 uds / 5+)
        # o precio tachado vs oferta. Tomamos el MAYOR: precio por 1 unidad, estimación conservadora.
        # Nunca se infiere recompra de aquí.
        sell = max(prices)
        conf = "MEDIUM" if len(prices) == 2 else "LOW"
        return sell, None, f"OK venta; {len(prices)} precios en bloque (tramos/tachado?), se usa el mayor", conf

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

        # Se cuentan EJECUCIONES distintas (timestamps), no filas: en cada chequeo pueden guardarse
        # varias filas de la misma tienda/marca (tarjeta + ficha de producto).
        ejecuciones = set()
        path = self.cfg.get("physical_history_file", "historico_primas_oro_fisico.csv")
        horas = float(self.cfg.get("physical_consistency_window_h", 72))

        try:
            if os.path.exists(path):
                hist = pd.read_csv(path)
                if not hist.empty:
                    ts = pd.to_datetime(hist.get("timestamp"), errors="coerce")
                    hist = hist[ts >= datetime.now() - timedelta(hours=horas)]
                    for _, row in hist.iterrows():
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
                            ejecuciones.add(str(row.get("timestamp")))
        except Exception as e:
            return 1, 1 >= min_runs, f"no se pudo validar histórico: {e}"

        count = 1 + len(ejecuciones)  # + ejecución actual
        ok = count >= min_runs
        detail = (f"{count} ejecuciones coherentes en {horas:.0f}h (mín. {min_runs})" if ok
                  else f"{count}/{min_runs} ejecuciones coherentes")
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
        if brand:  # solo se detectan marcas/monedas de la lista blanca (LBMA / bullion líquido)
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

        self._precio_ref_fisico = precio_ref_eur  # usado por _precio_fisico_valido
        ofertas = []
        trabajos = [(t, tipo, u) for t in self._tiendas_activas() for tipo in self._tipos_a_buscar()
                    for u in self._urls_tienda(t, tipo)]
        for tienda, tipo, url in trabajos:
            site = tienda["site"]
            self._perfil_actual = tipo
            try:
                soup = self._fetch_soup(url)
                blocks = self._extraer_bloques_producto_oro(soup, url)

                # Si es una categoría, rastreamos páginas de producto concretas para mejorar la prima.
                for link in self._extraer_product_links_oro(soup, url):
                    try:
                        time.sleep(float(self.cfg.get("pausa_entre_peticiones_s", 0.5)))
                        psoup = self._fetch_soup(link["url"])
                        product_blocks = self._extraer_bloques_producto_oro(psoup, link["url"])
                        json_prices = self._extraer_precio_json_ld(psoup)
                        disponible = self._disponibilidad_json_ld(psoup)
                        if disponible is False:
                            for b in product_blocks:
                                b["sin_stock"] = True
                        if json_prices:
                            product_blocks.insert(0, {
                                "text": f"{link['text']} precio JSON-LD {' '.join(str(p) for p in json_prices)} €",
                                "method": "json_ld",
                                "url": link["url"],
                                "forced_prices": json_prices,
                                "sin_stock": disponible is False,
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
                        "tipo": tipo,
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
                    oferta.update(self.calcular_coste_total(tienda, sell_price))
                    oferta = self._validar_oferta_contra_referencia(oferta, precio_ref_eur)

                    # Sin stock: se guarda en debug pero nunca entra en ranking ni en alertas.
                    oferta["en_stock"] = not (block_info.get("sin_stock") or self._detectar_sin_stock(block))
                    if not oferta["en_stock"]:
                        oferta["ranking_eligible"] = False
                        oferta["physical_confidence"] = "LOW"
                        oferta["status"] = f"Sin stock en la web; {oferta.get('status', '')}".rstrip("; ")
                        oferta["physical_score_detail"] = "sin stock"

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
                    "tipo": tipo,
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

        self._perfil_actual = None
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

    def _tiendas_activas(self):
        return [t for t in self.cfg.get("tiendas_oro", []) if t.get("activa", True)]

    def diagnosticar_tiendas(self, precio_ref_eur=None, al_terminar_tienda=None):
        """Explica tienda a tienda por qué da (o no) precio. Para arreglar parsers: pega la salida.
        al_terminar_tienda(linea): callback para mostrar cada resultado en cuanto está listo."""
        lineas = []
        self._precio_ref_fisico = precio_ref_eur
        tiendas = self._tiendas_activas()
        inactivas = [t["site"] for t in self.cfg.get("tiendas_oro", []) if not t.get("activa", True)]
        if inactivas and al_terminar_tienda:
            al_terminar_tienda(f"⏸️  Desactivadas (activa=False): {', '.join(inactivas)}")
        for i, tienda in enumerate(tiendas, 1):
            tipo_diag = self._tipos_a_buscar()[0]
            urls_diag = self._urls_tienda(tienda, tipo_diag)
            site, url = tienda["site"], (urls_diag[0] if urls_diag else tienda.get("url"))
            n_antes = len(lineas)
            if not urls_diag:
                lineas.append(f"⏭️  {site}: sin URL de {tipo_diag}s configurada (añade 'url_monedas' / 'url')")
                if al_terminar_tienda:
                    for l in lineas[n_antes:]:
                        al_terminar_tienda(l)
                continue
            if al_terminar_tienda:
                print(f"   … [{i}/{len(tiendas)}] {site}", end="\r", flush=True)
            try:
                headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124 Safari/537.36",
                           "Accept-Language": "es-ES,es;q=0.9,en;q=0.8"}
                r = requests.get(url, headers=headers, timeout=25)
                html_txt = r.text or ""
                # Solo es bloqueo si la respuesta es de error o una página pequeña de verificación
                # (muchas webs normales incluyen reCAPTCHA en formularios).
                bloqueo = (r.status_code in (403, 429, 503) or len(html_txt) < 30000) and any(
                    x in html_txt.lower() for x in ("cf-challenge", "just a moment", "captcha", "access denied"))
                if not r.ok:
                    lineas.append(f"❌ {site}: HTTP {r.status_code}{' (bloqueo anti-bot)' if bloqueo else ''} — {url}")
                    continue
                soup = BeautifulSoup(html_txt, "html.parser")
                self._perfil_actual = tipo_diag
                bloques = self._extraer_bloques_producto_oro(soup, url)
                oz = [b for b in bloques if self._es_lingote_1oz_objetivo(b["text"])]
                con_precio = [b for b in oz if self._extraer_precios_fisicos(b["text"])]
                links = self._extraer_product_links_oro(soup, url)
                cfg_bak = self.cfg.get("tiendas_oro")
                self.cfg["tiendas_oro"] = [tienda]
                dbg_bak = self.cfg.get("physical_debug_file")
                self.cfg["physical_debug_file"] = None
                try:
                    ofertas = self.obtener_precios_oro_fisico(precio_ref_eur)
                finally:
                    self.cfg["tiendas_oro"] = cfg_bak
                    self.cfg["physical_debug_file"] = dbg_bak
                validas = [o for o in ofertas if o.get("sell_price") and o.get("ranking_eligible", True)]
                descartadas = [o for o in ofertas if o.get("sell_price") and not o.get("ranking_eligible", True)]
                info = (f"HTML {len(html_txt)//1024}KB, bloques {len(bloques)}, 1oz {len(oz)}, "
                        f"1oz con precio {len(con_precio)}, enlaces producto {len(links)}")
                if validas:
                    mejor = min(validas, key=lambda o: o["sell_price"])
                    lineas.append(f"✅ {site}: {mejor['brand']} {mejor['sell_price']:,.2f}€ "
                                  f"(prima {mejor.get('premium_pct') or 0:+.2f}%) → {self.texto_coste_total(mejor)} · "
                                  f"{self.texto_envio(mejor)} · {len(validas)} ofertas · {info}")
                elif descartadas:
                    d = descartadas[0]
                    lineas.append(f"⚠️ {site}: precio descartado {d['sell_price']:,.2f}€ — {d.get('status')} · {info}")
                else:
                    pista = ("web con bloqueo anti-bot" if bloqueo else
                             "precios cargados con JavaScript o formato no reconocido" if oz and not con_precio else
                             "no encuentro lingotes 1 oz de marcas LBMA en la página" if not oz and not links else
                             "enlaces de producto sin precio legible")
                    ejemplo = (oz[0]["text"][:160] if oz else "")
                    lineas.append(f"❌ {site}: sin precio — {pista} · {info}" + (f"\n     ejemplo: {ejemplo}" if ejemplo else ""))
            except Exception as ex:
                lineas.append(f"❌ {site}: error {type(ex).__name__}: {str(ex)[:150]}")
            finally:  # se ejecuta también tras 'continue' (p.ej. HTTP 403)
                if al_terminar_tienda:
                    for l in lineas[n_antes:]:
                        al_terminar_tienda(l)
        return lineas

    def ranking_tiendas(self, ofertas, n=3):
        """Mejor oferta válida de cada tienda, ordenadas por coste real (precio + envío conocido).
        Prioriza las confirmadas en varias ejecuciones."""
        validas = [o for o in (ofertas or []) if o.get("sell_price") and o.get("ranking_eligible", True)
                   and o.get("pago_ok", True)]
        por_tienda = {}
        for o in sorted(validas, key=lambda x: (not x.get("consistency_ok"), x.get("coste_total") or x["sell_price"])):
            por_tienda.setdefault(o["site"], o)
        return sorted(por_tienda.values(), key=lambda x: x.get("coste_total") or x["sell_price"])[:n]

    def texto_top_tiendas(self, ofertas, n=3, html_=True):
        top = self.ranking_tiendas(ofertas, n)
        if not top:
            return ""
        e = self._tg_escape if html_ else (lambda x: "" if x is None else str(x))
        base = top[0].get("coste_total") or top[0]["sell_price"]
        lineas = []
        for i, o in enumerate(top, 1):
            coste = o.get("coste_total") or o["sell_price"]
            dif = "" if i == 1 else f" (+{coste - base:,.0f}€)"
            conf = "" if o.get("consistency_ok") else " · sin confirmar"
            sin_env = "" if o.get("coste_total_verificado", True) else " + envío?"
            tipo_txt = f" ({o.get('tipo')})" if self.cfg.get("producto") == "ambos" and o.get("tipo") else ""
            lineas.append(f"{i}. {e(o['site'])} · {e(o.get('brand'))}{tipo_txt} · <b>{coste:,.2f}€</b>{sin_env}{dif} "
                          f"(web {o['sell_price']:,.2f}€ · prima {o.get('premium_pct') or 0:.2f}%) · "
                          f"{e(self.texto_envio(o))}{conf}")
        return "\n".join(lineas)

    def calcular_coste_total(self, tienda, precio):
        """Lo que pagarías de verdad por 1 unidad: precio + recargo de pago + envío (o recogida)."""
        forma = str(self.cfg.get("forma_pago", "transferencia")).lower()
        recargo = float((tienda.get("recargos_pago_pct") or {}).get(forma, 0) or 0)
        solo = tienda.get("solo_formas_pago")
        pago_ok = (not solo) or forma in solo

        envio_dom = tienda.get("envio_eur")
        gratis = tienda.get("envio_gratis_desde")
        if gratis is not None and precio >= gratis:
            envio_dom = 0.0
        recogida = tienda.get("recogida")
        if self.cfg.get("entrega", "envio") == "recogida" and recogida:
            envio, modo = 0.0, "recogida"
        else:
            envio, modo = envio_dom, "envio"

        base = precio * (1 + recargo / 100)
        total = base + (envio or 0)
        return {
            "recargo_pago_pct": recargo, "pago_ok": pago_ok, "forma_pago": forma,
            "pago_nota": tienda.get("pago_nota"),
            "envio_eur": envio, "envio_domicilio_eur": envio_dom, "recogida": recogida, "entrega": modo,
            "coste_total": round(total, 2),
            "coste_total_verificado": envio is not None,
        }

    @staticmethod
    def texto_envio(oferta):
        if not oferta:
            return ""
        partes = []
        if oferta.get("entrega") == "recogida":
            partes.append(f"recogida {oferta.get('recogida')}")
        elif oferta.get("envio_eur") is None:
            partes.append("envío no publicado (no incluido)")
        else:
            partes.append("envío gratis" if oferta["envio_eur"] == 0 else f"envío {oferta['envio_eur']:.2f}€")
            if oferta.get("recogida"):
                partes.append("o recogida en Madrid")
        if oferta.get("recargo_pago_pct"):
            partes.append(f"recargo {oferta.get('forma_pago')} {oferta['recargo_pago_pct']:.1f}%")
        if oferta.get("pago_ok") is False:
            partes.append(f"⚠️ no admite {oferta.get('forma_pago')}")
        return " · ".join(partes)

    def texto_coste_total(self, oferta):
        """'4.012,30€ total (3.997,30 + envío 15,00)' — lo que pagarías por 1 oz."""
        if not oferta or not oferta.get("sell_price"):
            return "N/D"
        p = oferta["sell_price"]
        extras = []
        if oferta.get("recargo_pago_pct"):
            extras.append(f"recargo {p * oferta['recargo_pago_pct'] / 100:,.2f}")
        if oferta.get("envio_eur"):
            extras.append(f"envío {oferta['envio_eur']:,.2f}")
        total = oferta.get("coste_total") or p
        aviso = "" if oferta.get("coste_total_verificado", True) else " + envío sin publicar"
        return (f"{total:,.2f}€ total ({p:,.2f} + {' + '.join(extras)}){aviso}" if extras
                else f"{total:,.2f}€ total{aviso}")

    def reverificar_oferta(self, oferta):
        """Vuelve a abrir la página de la oferta justo antes de usarla para avisar.

        Devuelve (ok, detalle): True = sigue en stock y a un precio dentro de la tolerancia,
        False = agotada o el precio ya no aparece, None = no se pudo comprobar (fallo de red).
        """
        url = oferta.get("url")
        if not url:
            return None, "sin URL para reverificar"
        tol = float(self.cfg.get("physical_consistency_price_tolerance_pct", 1.5)) / 100
        precio = float(oferta.get("sell_price") or 0)
        perfil_prev = getattr(self, "_perfil_actual", None)
        self._perfil_actual = oferta.get("tipo") or perfil_prev
        try:
            soup = self._fetch_soup(url)
        except Exception as e:
            self._perfil_actual = perfil_prev
            return None, f"no se pudo reverificar ({type(e).__name__})"
        try:
            if self._disponibilidad_json_ld(soup) is False:
                return False, "agotada al reverificar (JSON-LD)"
            marca = oferta.get("brand")
            precios, agotada = list(self._extraer_precio_json_ld(soup)), False
            for b in self._extraer_bloques_producto_oro(soup, url):
                txt = b["text"]
                if not self._es_lingote_1oz_objetivo(txt):
                    continue
                if marca and self._detectar_marca_lingote(txt) != marca:
                    continue
                bloque_precios = self._extraer_precios_fisicos(txt)
                if self._detectar_sin_stock(txt):
                    if any(abs(pp - precio) <= precio * tol for pp in bloque_precios) or not bloque_precios:
                        agotada = True
                    continue
                precios.extend(bloque_precios)
            cerca = [pp for pp in precios if abs(pp - precio) <= precio * tol]
            if cerca:
                actual = min(cerca, key=lambda pp: abs(pp - precio))
                cambio = (actual - precio) / precio * 100 if precio else 0
                return True, f"reverificada: en stock a {actual:,.2f} € ({cambio:+.2f}%)"
            if agotada:
                return False, "agotada al reverificar"
            return False, f"precio {precio:,.2f} € ya no aparece en la página (±{tol*100:.1f}%)"
        finally:
            self._perfil_actual = perfil_prev

    def mejor_oferta_reverificada(self, ofertas, max_intentos=3):
        """Mejor oferta, pero comprobando su página otra vez. Si falla, pasa a la siguiente."""
        mejor = self.resumir_mejor_oferta_oro_fisico(ofertas)
        if not self.cfg.get("reverificar_mejor_oferta", True):
            return mejor
        for _ in range(max_intentos):
            if not mejor:
                return None
            ok, detalle = self.reverificar_oferta(mejor)
            mejor["reverificada"] = ok
            mejor["status"] = f"{mejor.get('status', '')}; {detalle}".lstrip("; ")
            print(f"    🔁 {esc(mejor.get('site'))} {esc(mejor.get('brand'))}: {detalle}")
            if ok is not False:
                return mejor   # True = confirmada; None = sin red, se usa como antes pero queda anotado
            mejor["ranking_eligible"] = False
            mejor["physical_confidence"] = "LOW"
            time.sleep(float(self.cfg.get("pausa_entre_peticiones_s", 0.5)))
            mejor = self.resumir_mejor_oferta_oro_fisico(ofertas)
        return mejor

    def resumir_mejor_oferta_oro_fisico(self, ofertas):
        """Devuelve la mejor oferta válida.

        Prioriza ofertas plausibles contra spot. Si hay alguna con consistencia
        multiejecución, la usa primero; si no, devuelve la mejor plausible pero
        marcada como pendiente de confirmación.
        """
        validas = [o for o in ofertas if o.get("sell_price") is not None and o.get("ranking_eligible", True)
                   and o.get("pago_ok", True)]  # descarta tiendas que no admiten tu forma de pago
        if not validas:
            return None

        consistentes = [o for o in validas if o.get("consistency_ok") is True]
        universo = consistentes if consistentes else validas

        BRAND_PRIORITY = dict(PRIORIDAD_LINGOTES)
        BRAND_PRIORITY.update({nombre: prio for nombre, _, prio in MONEDAS_1OZ.values()})

        return sorted(
            universo,
            key=lambda x: (
                x.get("coste_total") or x.get("sell_price") or 999999,   # precio + envío conocido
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

        # Solo puntúa agotamiento bajista. (Antes también puntuaba MACD alcista, lo contrario de comprar en caída.)
        if divergencia:
            p = 1; txt = f"MACD: histograma negativo mejorando — agotamiento bajista ✅"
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

        # Solo puntúa capitulación: volumen muy alto EN VELA BAJISTA. (Antes puntuaba volumen bajo y alto a la vez.)
        # Ojo: el volumen de GC=F tiene saltos en los rolls de contrato; es un indicador ruidoso.
        vela_bajista = float(ultima["Close"]) < float(pen_ult["Close"])
        if not self.cfg.get("usar_volumen", False):
            # Tu registro real mostró vol_ratio ~13x intradía y ~1x de madrugada: el volumen de la vela
            # diaria en curso que da yfinance para GC=F no es comparable con la media. Desactivado.
            p = 0; txt = f"Volumen desactivado (dato de yfinance poco fiable; {vol_ratio_raw:.1f}x)"
        elif vol_ratio_raw > 2.5 and vela_bajista:
            txt_cap = f"{vol_ratio:.1f}x cap" if vol_ratio_raw != vol_ratio else f"{vol_ratio:.1f}x"
            p = 1; txt = f"Volumen muy alto en vela bajista ({txt_cap}) — posible capitulación ✅"
        else:
            p = 0; txt = f"Volumen {vol_ratio_raw:.1f}x — sin capitulación"
        puntos += p
        detalle["volumen"] = {"pts": p, "ratio": vol_ratio_raw, "ratio_cap": vol_ratio, "txt": txt}

        # ── 9. SOPORTE TÉCNICO (0-3 pts) ─────────────────
        soportes = self.soportes_actuales or self.cfg["soportes"]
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

        ath = float(self.cfg.get("ath_usd", 5595))
        resumen_indicadores = "\n".join([
            f"  - {k}: {v['txt']} ({v['pts']} pts)"
            for k, v in detalle.items()
        ])

        prompt = f"""
Eres un analista técnico y macro experto en oro (XAU/USD). Tu rol es complementar un sistema de puntuación técnica con contexto macro y matices cualitativos.

DATOS TÉCNICOS (ya calculados):
- Precio actual: ${precio:.2f} USD/oz
- Caída últimos {self.cfg['ventana_caida']} días: {caida_pct:.2f}%
- Puntuación técnica: {puntuacion}/19 puntos

DESGLOSE DE INDICADORES:
{resumen_indicadores}

DXY (Índice Dólar): {"{:.2f}".format(dxy_precio) if dxy_precio else "no disponible"}

REFERENCIAS:
- Fecha de hoy: {datetime.now().strftime('%d/%m/%Y')}
- ATH oro: ${ath:,.0f} ({self.cfg.get('ath_fecha', 'N/D')}) → precio actual {((precio - ath) / ath * 100):+.1f}% vs ATH

No tienes datos macro en tiempo real: si no estás seguro de un dato de actualidad, dilo en vez de inventarlo.
Pon "confirmacion": false solo si ves un motivo concreto para NO comprar ahora (eso bloquea la compra).
"ajuste_importe": -1 reduce una onza si la señal pedía 2; 0 mantiene. Un +1 solo se aplica con puntuación alta.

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
        # confirmacion=None significa "IA no disponible": no veta, pero el mensaje lo deja claro.
        if self.client is None:
            return {
                "confirmacion": None,
                "contexto_macro": "Claude no configurado: falta ANTHROPIC_API_KEY",
                "riesgo_principal": "Revisa manualmente la señal antes de comprar",
                "catalizador_positivo": "No evaluado",
                "ajuste_importe": 0,
                "nota_final": "Usa solo la puntuación técnica hasta configurar Claude"
            }

        try:
            response = self.client.messages.create(
                model=self.cfg.get("claude_model", "claude-sonnet-4-5"),
                max_tokens=600,
                messages=[{"role": "user", "content": prompt}]
            )
            texto = response.content[0].text.strip()
            texto = texto.replace("```json", "").replace("```", "").strip()
            # Por si Claude añade texto alrededor del JSON
            m = re.search(r"\{.*\}", texto, re.DOTALL)
            data = json.loads(m.group(0) if m else texto)
            if not isinstance(data.get("confirmacion"), bool):
                data["confirmacion"] = None
            try:
                data["ajuste_importe"] = max(-1, min(1, int(data.get("ajuste_importe", 0) or 0)))
            except (TypeError, ValueError):
                data["ajuste_importe"] = 0
            return data
        except Exception as e:
            print(f"❌ Error Claude API: {e}")
            return {
                "confirmacion": None,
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
                "detalle": "No hay precio físico fiable de 1 oz (moneda/lingote). Confirma tienda/precio antes de ejecutar.",
                "conviccion": "BAJA",
            }

        premium = mejor_fisico.get("premium_pct")
        physical_score = mejor_fisico.get("physical_score", 0) or 0
        # Coste por onza = total real (precio + recargo de pago + envío). Con 2 oz el envío se cuenta dos veces:
        # estimación algo conservadora.
        precio_lingote = mejor_fisico.get("coste_total") or mejor_fisico.get("sell_price")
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

    def aplicar_claude_a_accion(self, accion, analisis_claude, puntuacion):
        """Da a Claude un papel real en modo 1 oz: vetar o recortar, nunca forzar compra con score bajo."""
        accion = dict(accion)
        onzas = int(accion.get("onzas", 0) or 0)
        if onzas <= 0:
            return accion, "sin efecto (no había compra)"

        conf = analisis_claude.get("confirmacion")
        aj = int(analisis_claude.get("ajuste_importe", 0) or 0)
        precio = accion.get("precio_lingote") or 0

        if conf is False and self.cfg.get("claude_puede_vetar", True):
            accion.update({
                "onzas": 0,
                "accion": "NO COMPRAR — VETO IA",
                "conviccion": "BLOQUEADA",
                "coste_estimado": 0.0,
                "detalle": f"Claude no confirma la señal: {analisis_claude.get('riesgo_principal', 'ver análisis')}. Revisa manualmente.",
            })
            return accion, "veto: Claude no confirma"

        if aj == -1 and onzas > 1:
            onzas -= 1
            accion.update({"onzas": onzas, "accion": f"COMPRAR {onzas} OZ",
                           "coste_estimado": round(precio * onzas, 2)})
            return accion, "-1 oz por análisis IA"

        if aj == 1 and not self._dca_activo() and onzas < int(self.cfg.get("onzas_max_maxima", 2)) \
                and puntuacion >= max(10, self.cfg.get("min_score_para_aumentar_ia", 7)):
            onzas += 1
            accion.update({"onzas": onzas, "accion": f"COMPRAR {onzas} OZ",
                           "coste_estimado": round(precio * onzas, 2)})
            return accion, "+1 oz por análisis IA (score ≥10)"

        if conf is None:
            return accion, "IA no disponible: señal sin confirmar"
        return accion, "sin ajuste IA"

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
        accion_fisica = self.ajustar_accion_dca(accion_fisica, puntuacion,
                                                self._cartera_actual or self.estado_cartera(precio_eur))
        accion_fisica, ajuste_ia_1oz_txt = self.aplicar_claude_a_accion(accion_fisica, analisis_claude, puntuacion)
        cartera = self._cartera_actual or self.estado_cartera(precio_eur)
        accion_fisica, limites_txt = self.aplicar_limites_cartera(accion_fisica, cartera)
        if self.cfg.get("modo_lingote_1oz", True):
            ajuste_txt = ajuste_ia_1oz_txt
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
💶 Precio web: {mejor_fisico.get('sell_price'):,.2f}€ → <b>{esc(self.texto_coste_total(mejor_fisico))}</b>
📌 Prima vs referencia: <b>{prima_txt}</b> ({alerta_prima})
♻️ Spread recompra: <b>{spread_txt}</b>
📊 Score físico: <b>{mejor_fisico.get('physical_score', 0)}/5</b> | Confianza: <b>{esc(mejor_fisico.get('physical_confidence', 'N/D'))}</b>
🧪 Consistencia: <b>{esc(mejor_fisico.get('consistency_detail', 'N/D'))}</b>
🔎 Validación: <b>{esc(mejor_fisico.get('status', 'N/D'))}</b>
🚚 Entrega/pago: {esc(self.texto_envio(mejor_fisico))}{(' · ' + esc(mejor_fisico.get('pago_nota'))) if mejor_fisico.get('pago_nota') else ''}
🥇 <b>Dónde comprar</b> (coste real):
{self.texto_top_tiendas(ofertas_fisicas)}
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
✔️ Confirma señal: <b>{ {True: 'SÍ', False: 'NO'}.get(analisis_claude.get('confirmacion'), 'N/D (IA no disponible)') }</b>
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
💼 Límites: <b>{esc(limites_txt)}</b>
💼 Cartera: {esc(self.texto_cartera(cartera))}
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
            print(f"❌ Telegram: {self._ocultar_token(e)}")
            return False


    COLS_DIARIO = [
        "fecha", "hora", "precio_usd", "precio_eur", "caida_pct", "score", "puntos",
        "senal", "accion", "onzas", "tienda", "marca", "prima_pct", "coste_total",
        "prima_percentil", "reverificada",
    ]

    def registrar_dia(self, precio, precio_eur, caida_pct, puntuacion, detalle, accion,
                      caida_activa, mejor_fisico, info_prima, ahora=None):
        """Guarda/actualiza la fila de HOY en el registro diario (una por día, la del último chequeo)."""
        path = self.cfg.get("registro_diario_file")
        if not path:
            return
        ahora = ahora or datetime.now()
        mf = mejor_fisico or {}
        onzas = int((accion or {}).get("onzas", 0) or 0)
        fila = {
            "fecha": ahora.strftime("%Y-%m-%d"), "hora": ahora.strftime("%H:%M"),
            "precio_usd": round(precio, 2) if precio else "",
            "precio_eur": round(precio_eur, 2) if precio_eur else "",
            "caida_pct": round(caida_pct, 2) if caida_pct is not None else "",
            "score": puntuacion,
            "puntos": "|".join(f"{k}:{v.get('pts', 0)}" for k, v in (detalle or {}).items()
                               if isinstance(v, dict)),
            "senal": bool(caida_activa and onzas > 0),
            "accion": (accion or {}).get("accion", ""), "onzas": onzas,
            "tienda": mf.get("site", ""), "marca": mf.get("brand", ""),
            "prima_pct": mf.get("premium_pct", ""), "coste_total": mf.get("coste_total", ""),
            "prima_percentil": round(info_prima["percentil"]) if info_prima and info_prima.get("percentil") is not None else "",
            "reverificada": mf.get("reverificada", ""),
        }
        try:
            filas = []
            if os.path.exists(path):
                with open(path, newline="", encoding="utf-8") as f:
                    filas = [r for r in csv.DictReader(f) if r.get("fecha") != fila["fecha"]]
            filas.append(fila)
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=self.COLS_DIARIO, quoting=csv.QUOTE_ALL, extrasaction="ignore")
                w.writeheader()
                w.writerows(filas)
            os.replace(tmp, path)   # escritura atómica: un corte a mitad no deja el fichero roto
        except Exception as e:
            print(f"⚠️ Registro diario: {e}")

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
        # El histórico físico ya NO se guarda aquí: se guarda en cada chequeo (ver chequear()).

    # ──────────────────────────────────────────────────────
    # CHEQUEO PRINCIPAL
    # ──────────────────────────────────────────────────────
    def chequear(self, solo_consulta=False):
        """solo_consulta=True: calcula y muestra todo con los últimos datos (p.ej. el cierre del viernes)
        pero NO envía alertas, NO guarda histórico de primas y NO cuenta fallos. Se usa con el mercado cerrado."""
        ahora = datetime.now().strftime("%H:%M")
        mercado_abierto = self.mercado_abierto()
        if not mercado_abierto and not solo_consulta:
            print(f"\n[{ahora}] 💤 Mercado de futuros de oro cerrado (fin de semana o pausa diaria) — sin alertas")
            if self.ultimo_estado is None:
                # Primera vez: consulta con los datos del cierre para que el dashboard y /estado tengan datos
                self.chequear(solo_consulta=True)
            return
        solo_consulta = solo_consulta or not mercado_abierto
        print(f"\n[{ahora}] 🔍 {'Consultando datos del último cierre (mercado cerrado, sin alertas)' if solo_consulta else 'Chequeando precio del oro'}...")

        # 1. Datos
        df_d = self.obtener_datos_diarios()
        if not solo_consulta:
            self._registrar_resultado("datos yfinance", df_d is not None, "No llegan datos diarios de GC=F")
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
        # iloc[-1] es hoy → hace N sesiones es iloc[-(N+1)] (antes se usaba iloc[-N] = N-1 sesiones)
        n = self.cfg["ventana_caida"]
        precio_ref = float(df_d["Close"].iloc[-(n + 1)]) if len(df_d) > n else float(df_d["Close"].iloc[0])
        caida_pct = (precio - precio_ref) / precio_ref * 100
        precio_eur = precio / eurusd if eurusd else None

        # 2.b Precios físicos 1 oz en tiendas. Complementa la decisión con DÓNDE comprar.
        ofertas_fisicas = self.obtener_precios_oro_fisico(precio_eur)
        self._ofertas_actuales = ofertas_fisicas
        # Con mercado abierto se reabre la página de la mejor oferta: no avisar de algo agotado o con
        # otro precio. En consulta (mercado cerrado / comandos) basta con el ranking.
        mejor_fisico = (self.resumir_mejor_oferta_oro_fisico(ofertas_fisicas) if solo_consulta
                        else self.mejor_oferta_reverificada(ofertas_fisicas))
        # Histórico físico en CADA chequeo y de TODAS las ofertas plausibles (no solo la mejor ni solo con alerta),
        # para que la confirmación multiejecución pueda acumular ejecuciones de verdad.
        for o in ofertas_fisicas:
            if not solo_consulta and o.get("sell_price") is not None and o.get("ranking_eligible", True):
                self.registrar_historico_fisico(o, precio_eur)
        if self.cfg.get("scraping_tiendas_activo", True) and not solo_consulta:
            errores = [f"{o.get('site')}: {o.get('status')}" for o in ofertas_fisicas
                       if str(o.get("status", "")).startswith("ERROR")]
            self._registrar_resultado("tiendas oro físico", mejor_fisico is not None,
                                      "Ninguna tienda da precio válido.\n" + "\n".join(errores[:4]))

        # Cartera real y prima vs histórico
        cartera = self.estado_cartera(precio_eur)
        self._cartera_actual = cartera
        info_prima = self.percentil_prima(mejor_fisico)

        # Niveles dinámicos actualizados antes de calcular puntuación.
        soportes_dyn, resistencias_dyn = self.calcular_niveles_dinamicos(df_d, precio)
        self.soportes_actuales = soportes_dyn        # CONFIG queda intacto
        self.resistencias_actuales = resistencias_dyn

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

        soportes     = self.soportes_actuales or self.cfg["soportes"]
        resistencias = self.resistencias_actuales or self.cfg["resistencias"]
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
            print(f"      Pagarías:        {self.texto_coste_total(mejor_fisico)}  "
                  f"[{self.cfg.get('forma_pago')}, {self.cfg.get('entrega')}]")
            print(f"      Prima vs ref.:   {prima_txt} ({alerta_prima}) | Spread recompra: {spread_txt}")
            print(f"      Score físico:    {mejor_fisico.get('physical_score', 0)}/5 | Confianza: {esc(mejor_fisico.get('physical_confidence', 'N/D'))} | {mejor_fisico.get('status', '')}")
            print(f"      Consistencia:    {esc(mejor_fisico.get('consistency_detail', 'N/D'))}")
            print(f"      Prima histórica: {self.texto_percentil_prima(info_prima)}")
            print(f"      Entrega:         {self.texto_envio(mejor_fisico)}")
            otras = [o for o in ofertas_fisicas if o.get("sell_price") and o.get("ranking_eligible", True)]
            vistos, top = set(), []
            for o in sorted(otras, key=lambda x: x.get("coste_total") or x["sell_price"]):
                if o["site"] in vistos:
                    continue
                vistos.add(o["site"]); top.append(o)
            if len(top) > 1:
                print("      Ranking tiendas: " + " | ".join(
                    f"{o['site']} {o['sell_price']:,.0f}€ ({o.get('premium_pct') or 0:+.1f}%)" for o in top[:6]))
            sin_precio = [t["site"] for t in self._tiendas_activas() if t["site"] not in vistos]
            if sin_precio:
                print(f"      Sin precio válido: {', '.join(sin_precio)}  (ver {self.cfg.get('physical_debug_file')} o --tiendas)")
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

        # Cartera
        print(f"  💼  CARTERA")
        print(SEP)
        print(f"  {self.texto_cartera(cartera)}")
        lim = [f"máx {self.cfg.get('max_onzas_mes')} oz/mes" if self.cfg.get('max_onzas_mes') is not None else None,
               f"máx {self.cfg.get('max_onzas_total')} oz total" if self.cfg.get('max_onzas_total') is not None else None,
               f"presupuesto {self.cfg.get('presupuesto_total_eur'):,.0f}€" if self.cfg.get('presupuesto_total_eur') is not None else None,
               f"{self.cfg.get('dias_min_entre_compras')}d entre compras" if self.cfg.get('dias_min_entre_compras') else None]
        print(f"  Límites: {', '.join(x for x in lim if x) or 'ninguno'}")
        print(SEP)

        # Resumen de acción
        print(f"  🎯  QUÉ HACER AHORA")
        print(SEP)
        if caida_pct <= -self.cfg["umbral_minimo"] and puntuacion_parcial >= 10:
            print(f"  ✅✅ SEÑAL ACTIVA — puntuación alta ({puntuacion_parcial}/19) → ver acción física abajo")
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
        accion_previa = self.ajustar_accion_dca(accion_previa, puntuacion_parcial, cartera)
        accion_previa, limites_txt = self.aplicar_limites_cartera(accion_previa, cartera)
        if self._dca_activo():
            cupo = self.estado_cupo_dca(cartera)
            estado_cupo = ("✅ cubierto" if cupo["pendiente"] <= 0 else
                           f"⏳ pendiente — {'¡fecha límite alcanzada!' if cupo['en_limite'] else 'compra en la primera señal o el día ' + str(cupo['dia_limite'])}")
            print(f"  Cupo DCA del mes → {cupo['hechas']:g}/{cupo['cupo']:g} oz {estado_cupo}")
        if limites_txt.startswith(("recorte", "bloqueado")):
            print(f"  Límites cartera → {limites_txt}")
        caida_activa = caida_pct <= -self.cfg["umbral_minimo"]
        if self.cfg.get("modo_lingote_1oz", True):
            if caida_activa:
                print(f"  Acción física → {accion_previa.get('accion')} | convicción {accion_previa.get('conviccion')}")
                if accion_previa.get("coste_estimado", 0) > 0:
                    print(f"  Coste estimado → {accion_previa.get('coste_estimado'):,.2f}€")
                print(f"  Nota → {accion_previa.get('detalle')}")
            else:
                # Sin caída mínima no hay señal: se muestra solo como escenario, nunca como orden.
                print(f"  Acción física → ESPERAR (caída {caida_pct:+.2f}%, falta llegar a -{self.cfg['umbral_minimo']}%)")
                if accion_previa.get("onzas", 0) > 0:
                    print(f"  Si la caída se activa con este score → {accion_previa.get('accion')} "
                          f"(~{accion_previa.get('coste_estimado', 0):,.2f}€, antes de validar con Claude)")
        elif importe_est > 0:
            print(f"  Si caída se activa → importe estimado: {importe_est}€ ({dec_est})")
        print(f"{SEP2}\n")

        fecha_vela = df_d.index[-1]
        self.ultimo_estado = {
            "hora": datetime.now().strftime("%d/%m %H:%M"), "precio": precio, "precio_eur": precio_eur,
            "caida": caida_pct, "score": puntuacion_parcial,
            "accion": (("Al reabrir, si sigue así → " if solo_consulta else "")
                       + (accion_previa.get("accion") if caida_activa else "ESPERAR (sin caída mínima)")),
            "mejor_fisico": mejor_fisico, "prima_percentil_txt": self.texto_percentil_prima(info_prima),
            "solo_consulta": solo_consulta,
            "datos_de": fecha_vela.strftime("%d/%m/%Y") if hasattr(fecha_vela, "strftime") else str(fecha_vela),
            "cartera_txt": self.texto_cartera(cartera),
            "ranking": [f"{o['site']} {o['sell_price']:,.0f}€ ({o.get('premium_pct') or 0:+.1f}%)" for o in top[:3]]
            if mejor_fisico and 'top' in locals() else [],
            "sin_precio": [t["site"] for t in self._tiendas_activas()
                           if t["site"] not in {o.get("site") for o in ofertas_fisicas
                                                if o.get("sell_price") and o.get("ranking_eligible", True)}],
        }
        self.estado["ultimo_estado"] = self.ultimo_estado  # persiste: /estado funciona tras reiniciar
        self._guardar_estado()

        if solo_consulta:
            print("    ℹ️  Mercado cerrado: datos del último cierre, sin alertas ni histórico.")
            return

        self.registrar_dia(precio, precio_eur, caida_pct, puntuacion_parcial, detalle_parcial,
                           accion_previa, caida_activa, mejor_fisico, info_prima)

        # Alerta de prima barata: independiente de la señal técnica
        if self.alertar_prima_barata(mejor_fisico, info_prima, precio_eur, cartera):
            print("    💎 Alerta de prima barata enviada")

        # Modo DCA: fecha límite del mes sin compra → aviso aunque no haya caída
        #    (si ahora mismo hay señal de compra, ya avisa la alerta normal: no duplicar)
        senal_ahora = caida_activa and int(accion_previa.get("onzas", 0) or 0) > 0
        if not senal_ahora and self.alertar_compra_mes_limite(mejor_fisico, precio_eur, cartera):
            print("    📅 Aviso de compra del mes (fecha límite) enviado")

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

        # 6. Evitar duplicados (persistente): una alerta por día y ACCIÓN.
        #    Si la acción cambia (ESPERAR → COMPRAR 1 OZ → COMPRAR 2 OZ) se vuelve a avisar.
        clave = f"senal_{datetime.now():%Y-%m-%d}_{accion_previa.get('accion')}"
        if self._ya_alertado(clave):
            print(f"    ⏭️ Ya se avisó hoy de: {accion_previa.get('accion')}")
            return

        # 6.b Solo se avisa por Telegram si hay que COMPRAR algo. Si la acción es esperar
        #     (score medio, límite de cartera, precio sin confirmar…) se apunta en el log una vez
        #     al día y queda para el "sigo vivo". Ahorra también la llamada a Claude.
        if (self.cfg.get("alertar_solo_compras", True) and self.cfg.get("modo_lingote_1oz", True)
                and int(accion_previa.get("onzas", 0) or 0) <= 0):
            print(f"    🔕 Sin compra ({accion_previa.get('accion')}) — no se envía Telegram")
            self.registrar(precio, precio_eur, caida_pct, puntuacion, detalle, "",
                           f"{decision} → {accion_previa.get('accion')}", 0, mejor_fisico)
            self._marcar_alertado(clave)
            return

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
        if telegram_ok:
            self._marcar_alertado(clave)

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
    # COMANDOS DE TELEGRAM (/compra, /cartera, /estado…)
    # ──────────────────────────────────────────────────────
    AYUDA_TG = (
        "🤖 <b>Comandos del monitor de oro</b>\n"
        "/compra ONZAS PRECIO [TIENDA] [MARCA] — apunta una compra\n"
        "   ej: <code>/compra 1 3967,06 Andorrano C Hafner</code>\n"
        "/cartera — tus compras y coste medio\n"
        "/estado — precio, score y mejor tienda del último chequeo\n"
        "/chequear — fuerza un chequeo ahora\n"
        "/borrar — deshace la última compra apuntada\n"
        "/tiendas — diagnóstico: qué tiendas dan precio y cuáles fallan\n"
        "/ayuda — esta ayuda"
    )

    TOKEN_RE = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{30,}$")

    def _token_valido(self):
        return bool(self.TOKEN_RE.match(str(self.cfg.get("telegram_token") or "").strip()))

    def _ocultar_token(self, texto):
        """Nunca imprimir el token (las excepciones de requests incluyen la URL completa)."""
        tok = str(self.cfg.get("telegram_token") or "")
        texto = str(texto)
        return texto.replace(tok, "***TOKEN***") if tok else texto

    def _telegram_activo(self):
        return (self.cfg.get("telegram_comandos", True) and not self.cfg.get("debug")
                and self.cfg.get("telegram_token") and self.cfg.get("telegram_chat_id")
                and not getattr(self, "_tg_comandos_desactivados", False))

    def _tg_get_updates(self, timeout=50):
        url = f"https://api.telegram.org/bot{self.cfg['telegram_token']}/getUpdates"
        params = {"timeout": timeout, "allowed_updates": json.dumps(["message"])}
        offset = self.estado.get("tg_offset")
        if offset is not None:
            params["offset"] = offset
        r = requests.get(url, params=params, timeout=timeout + 10)
        r.raise_for_status()
        return r.json().get("result", [])

    def inicializar_comandos_telegram(self):
        """Al arrancar sin offset guardado, descarta mensajes pendientes para no ejecutar órdenes viejas."""
        if not self._telegram_activo() or self.estado.get("tg_offset") is not None:
            return
        try:
            updates = self._tg_get_updates(timeout=0)
            if updates:
                self.estado["tg_offset"] = updates[-1]["update_id"] + 1
                self._guardar_estado()
        except Exception as e:
            print(f"⚠️ Telegram getUpdates: {e}")

    def procesar_comandos_telegram(self, timeout=50):
        """Long polling: espera hasta `timeout` s por mensajes y ejecuta los comandos.
        Solo obedece al chat configurado y ignora mensajes de más de 15 minutos."""
        if not self._telegram_activo():
            time.sleep(timeout)
            return
        try:
            updates = self._tg_get_updates(timeout=timeout)
            self._tg_errores_seguidos = 0
        except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectTimeout):
            return  # normal en long polling con red lenta: se reintenta en el siguiente ciclo, sin aviso
        except Exception as e:
            codigo = getattr(getattr(e, "response", None), "status_code", None)
            print(f"⚠️ Telegram getUpdates: {self._ocultar_token(e)}")
            if codigo in (401, 404):
                # Token inválido: no insistir cada 30 s. Se desactivan los comandos hasta reiniciar.
                self._tg_comandos_desactivados = True
                print("❌ Token de Telegram inválido (401/404). Comandos desactivados hasta reiniciar.\n"
                      "   Revisa TELEGRAM_TOKEN_ORO: formato 1234567890:AAF... y prueba --test-telegram")
            self._tg_errores_seguidos = getattr(self, "_tg_errores_seguidos", 0) + 1
            time.sleep(min(timeout, 30 * min(self._tg_errores_seguidos, 10)))  # espera creciente
            return
        for u in updates:
            self.estado["tg_offset"] = u["update_id"] + 1
            msg = u.get("message") or {}
            chat_id = str((msg.get("chat") or {}).get("id", ""))
            texto = (msg.get("text") or "").strip()
            if chat_id != str(self.cfg.get("telegram_chat_id")):
                print(f"⚠️ Telegram: mensaje ignorado de chat no autorizado {chat_id}")
                continue
            if time.time() - float(msg.get("date", 0)) > 15 * 60:
                print(f"⏭️ Telegram: comando antiguo ignorado: {texto[:40]}")
                continue
            if texto.startswith("/"):
                try:
                    respuesta = self.ejecutar_comando_telegram(texto)
                except Exception as e:
                    respuesta = f"❌ Error ejecutando el comando: {self._tg_escape(e)}"
                if respuesta:
                    self.enviar_telegram(self._limpiar_html_telegram(respuesta))
        if updates:
            self._guardar_estado()

    @staticmethod
    def _parse_num(txt):
        txt = str(txt).replace("€", "").strip()
        if "," in txt:
            txt = txt.replace(".", "").replace(",", ".")
        return float(txt)

    def ejecutar_comando_telegram(self, texto):
        partes = texto.split()
        cmd = partes[0].split("@")[0].lower()  # /compra@MiBot → /compra
        args = partes[1:]
        e = self._tg_escape

        if cmd in ("/start", "/ayuda", "/help"):
            return self.AYUDA_TG

        if cmd == "/compra":
            if len(args) < 2:
                return "Uso: <code>/compra ONZAS PRECIO [TIENDA] [MARCA]</code>\nej: <code>/compra 1 3967,06 Andorrano C Hafner</code>"
            try:
                onzas, precio = self._parse_num(args[0]), self._parse_num(args[1])
            except ValueError:
                return "❌ No entiendo las onzas o el precio. Ej: <code>/compra 1 3967,06 Andorrano</code>"
            if not (0 < onzas <= 20) or not (500 < precio < 20000):
                return f"❌ Valores raros ({onzas} oz a {precio} €/oz). No apunto nada; revisa y repite."
            tienda = args[2] if len(args) > 2 else ""
            marca = " ".join(args[3:]) if len(args) > 3 else ""
            fila = self.registrar_compra(onzas, precio, tienda, marca, nota="telegram")
            return (f"🧾 Apuntada: {fila['onzas']:g} oz × {fila['precio_oz_eur']:,.2f}€ = "
                    f"<b>{fila['total_eur']:,.2f}€</b> ({e(tienda)} {e(marca)})\n"
                    f"💼 {e(self.texto_cartera(self.estado_cartera((self.ultimo_estado or {}).get('precio_eur'))))}\n"
                    f"¿Error? /borrar")

        if cmd == "/borrar":
            fila = self.borrar_ultima_compra()
            if not fila:
                return "No hay compras apuntadas."
            return (f"🗑️ Borrada: {e(fila.get('fecha'))} · {e(fila.get('onzas'))} oz × {e(fila.get('precio_oz_eur'))}€ · "
                    f"{e(fila.get('tienda'))} {e(fila.get('marca'))}\n💼 {e(self.texto_cartera(self.estado_cartera()))}")

        if cmd == "/cartera":
            path = self.cfg.get("compras_file")
            lineas = []
            if path and os.path.exists(path):
                df = pd.read_csv(path)
                for _, r in df.tail(10).iterrows():
                    lineas.append(f"• {str(r['fecha'])[:10]} · {r['onzas']:g} oz × {float(r['precio_oz_eur']):,.0f}€ · "
                                  f"{e(r.get('tienda', ''))} {e(r.get('marca', ''))}")
            cartera = self.estado_cartera((self.ultimo_estado or {}).get("precio_eur"))
            cab = f"💼 <b>Cartera</b>\n{e(self.texto_cartera(cartera))}"
            return cab + ("\n\n" + "\n".join(lineas) if lineas else "")

        if cmd == "/estado":
            if not self.ultimo_estado:
                self.chequear(solo_consulta=not self.mercado_abierto())
            est = self.ultimo_estado
            abierto = self.mercado_abierto()
            if not est:
                return "No pude obtener datos (¿yfinance caído?). Prueba /chequear en unos minutos."
            fis = est.get("mejor_fisico") or {}
            fis_txt = (f"{e(fis.get('site'))} · {e(fis.get('brand'))} · <b>{e(self.texto_coste_total(fis))}</b> "
                       f"(prima {fis.get('premium_pct') or 0:.2f}%) · {e(self.texto_envio(fis))}") if fis.get("sell_price") else "N/D"
            origen = (f"datos del cierre {e(est.get('datos_de', ''))}, mercado cerrado"
                      if est.get("solo_consulta") or not abierto else "mercado abierto")
            return (f"📊 <b>Estado</b> (consulta {e(est['hora'])}; {origen})\n"
                    f"💰 ${est['precio']:,.0f} · {est.get('precio_eur') or 0:,.0f} €/oz · caída {est['caida']:+.2f}%\n"
                    f"🏆 Score {est['score']}/19 · <b>{e(est['accion'])}</b>\n"
                    f"🏪 {fis_txt}\n"
                    + (f"🥇 Top: {e(' | '.join(est['ranking']))}\n" if est.get("ranking") else "")
                    + (f"⚠️ Sin precio: {e(', '.join(est['sin_precio']))} (/tiendas)\n" if est.get("sin_precio") else "")
                    + f"📌 Prima: {e(est.get('prima_percentil_txt', ''))}\n"
                      f"💼 {e(est.get('cartera_txt') or self.texto_cartera(self.estado_cartera(est.get('precio_eur'))))}")

        if cmd == "/tiendas":
            self.enviar_telegram("🔎 Revisando tiendas (tarda ~1 min)…")
            ref = (self.ultimo_estado or {}).get("precio_eur")
            return "🏪 <b>Diagnóstico de tiendas</b>\n" + "\n".join(e(l) for l in self.diagnosticar_tiendas(ref))

        if cmd == "/chequear":
            abierto = self.mercado_abierto()
            self.enviar_telegram("🔍 Chequeando…" if abierto else "🔍 Mercado cerrado: consulto el último cierre y las tiendas (sin alertas)…")
            self.chequear(solo_consulta=not abierto)
            return self.ejecutar_comando_telegram("/estado")

        return f"No conozco {e(cmd)}.\n\n{self.AYUDA_TG}"

    # ──────────────────────────────────────────────────────
    # ESTADO PERSISTENTE (duplicados, avisos de salud)
    # ──────────────────────────────────────────────────────
    def _cargar_estado(self):
        path = self.cfg.get("estado_file")
        try:
            if path and os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    return json.load(f)
        except Exception as e:
            print(f"⚠️ No pude leer estado: {e}")
        return {"alertas": {}}

    def _guardar_estado(self):
        path = self.cfg.get("estado_file")
        if not path:
            return
        try:
            # Limpia claves de más de 7 días
            limite = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
            alertas = self.estado.get("alertas", {})
            self.estado["alertas"] = {k: v for k, v in alertas.items() if str(v)[:10] >= limite}
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self.estado, f, ensure_ascii=False, indent=2, default=str)
        except Exception as e:
            print(f"⚠️ No pude guardar estado: {e}")

    def _ya_alertado(self, clave):
        return clave in self.estado.get("alertas", {})

    def _marcar_alertado(self, clave):
        self.estado.setdefault("alertas", {})[clave] = datetime.now().isoformat(timespec="seconds")
        self._guardar_estado()

    # ──────────────────────────────────────────────────────
    # HORARIO DE MERCADO (futuros oro CME/COMEX)
    # ──────────────────────────────────────────────────────
    def mercado_abierto(self, ahora=None):
        """GC cotiza dom 18:00 → vie 17:00 hora de Nueva York, con pausa diaria 17:00-18:00.
        No contempla festivos (en festivo simplemente verás el mismo precio)."""
        if not self.cfg.get("respetar_horario_mercado", True):
            return True
        if ZoneInfo is None:
            return True
        ny = (ahora or datetime.now(ZoneInfo("Europe/Madrid"))).astimezone(ZoneInfo("America/New_York"))
        wd, h = ny.weekday(), ny.hour  # lunes=0 … domingo=6
        if wd == 5:
            return False
        if wd == 4 and h >= 17:
            return False
        if wd == 6 and h < 18:
            return False
        if h == 17:
            return False
        return True

    # ──────────────────────────────────────────────────────
    # CARTERA Y LÍMITES DE PRESUPUESTO
    # ──────────────────────────────────────────────────────
    COLS_COMPRAS = ["fecha", "onzas", "precio_oz_eur", "total_eur", "tienda", "marca", "nota"]

    def registrar_compra(self, onzas, precio_oz_eur, tienda="", marca="", nota="", fecha=None):
        """Apunta una compra REAL. Uso: python gold_dca_monitor.py --compra 1 3967.06 Andorrano "C Hafner" """
        path = self.cfg["compras_file"]
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        existe = os.path.exists(path)
        fila = {
            "fecha": fecha or datetime.now().strftime("%Y-%m-%d %H:%M"),
            "onzas": float(onzas),
            "precio_oz_eur": round(float(precio_oz_eur), 2),
            "total_eur": round(float(onzas) * float(precio_oz_eur), 2),
            "tienda": tienda, "marca": marca, "nota": nota,
        }
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=self.COLS_COMPRAS, quoting=csv.QUOTE_ALL)
            if not existe:
                w.writeheader()
            w.writerow(fila)
        return fila

    def borrar_ultima_compra(self):
        """Elimina la última línea del fichero de compras (deshacer un error). Devuelve la fila borrada."""
        path = self.cfg.get("compras_file")
        if not path or not os.path.exists(path):
            return None
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
        if df.empty:
            return None
        borrada = df.iloc[-1].to_dict()
        df.iloc[:-1].to_csv(path, index=False, quoting=csv.QUOTE_ALL)
        return borrada

    def estado_cartera(self, precio_eur_ref=None):
        """Resumen de compras reales: onzas, coste medio, compras del mes, días desde la última."""
        path = self.cfg.get("compras_file")
        vacio = {"onzas": 0.0, "invertido": 0.0, "coste_medio": None, "onzas_mes": 0.0,
                 "ultima_fecha": None, "dias_desde_ultima": None, "valor_recompra": None,
                 "resultado_eur": None, "resultado_pct": None, "n_compras": 0}
        if not path or not os.path.exists(path):
            return vacio
        try:
            df = pd.read_csv(path)
        except Exception as e:
            print(f"⚠️ No pude leer compras: {e}")
            return vacio
        if df.empty:
            return vacio
        df["fecha"] = pd.to_datetime(df["fecha"], errors="coerce")
        df["onzas"] = pd.to_numeric(df["onzas"], errors="coerce").fillna(0)
        df["total_eur"] = pd.to_numeric(df["total_eur"], errors="coerce").fillna(0)
        ahora = datetime.now()
        onzas = float(df["onzas"].sum())
        invertido = float(df["total_eur"].sum())
        mes = df[(df["fecha"].dt.year == ahora.year) & (df["fecha"].dt.month == ahora.month)]
        ultima = df["fecha"].max()
        res = dict(vacio)
        res.update({
            "onzas": onzas,
            "invertido": invertido,
            "coste_medio": invertido / onzas if onzas > 0 else None,
            "onzas_mes": float(mes["onzas"].sum()),
            "ultima_fecha": ultima,
            "dias_desde_ultima": (ahora - ultima).days if pd.notna(ultima) else None,
            "n_compras": len(df),
        })
        if precio_eur_ref and onzas > 0:
            valor = onzas * precio_eur_ref * (1 - float(self.cfg.get("spread_recompra_estimado_pct", 1.5)) / 100)
            res["valor_recompra"] = valor
            res["resultado_eur"] = valor - invertido
            res["resultado_pct"] = (valor - invertido) / invertido * 100 if invertido else None
        return res

    def _dca_activo(self):
        return self.cfg.get("dca_ventana_activo", False) and self.cfg.get("modo_lingote_1oz", True)

    def estado_cupo_dca(self, cartera):
        cupo = float(self.cfg.get("dca_onzas_mes", 1))
        hechas = float((cartera or {}).get("onzas_mes", 0))
        return {"cupo": cupo, "hechas": hechas, "pendiente": max(0.0, cupo - hechas),
                "dia_limite": int(self.cfg.get("dca_dia_limite", 25)),
                "en_limite": datetime.now().day >= int(self.cfg.get("dca_dia_limite", 25))}

    def ajustar_accion_dca(self, accion, puntuacion, cartera):
        """Modo DCA con ventana: la señal técnica decide el DÍA de la compra del mes, no si se compra."""
        if not self._dca_activo():
            return accion
        accion = dict(accion)
        onzas = int(accion.get("onzas", 0) or 0)
        precio = float(accion.get("precio_lingote") or 0)
        cupo = self.estado_cupo_dca(cartera)
        if onzas <= 0:
            return accion  # la parte física o el score no permiten comprar ahora
        if cupo["pendiente"] > 0:
            n = max(1, int(round(cupo["pendiente"])))
            accion.update({"onzas": n, "accion": f"COMPRA DEL MES — {n} OZ (señal)", "coste_estimado": round(precio * n, 2),
                           "detalle": f"Cupo del mes {cupo['hechas']:g}/{cupo['cupo']:g} oz. Hay señal: buen día para la compra mensual."})
            return accion
        if puntuacion >= int(self.cfg.get("dca_score_extra", 14)):
            accion.update({"onzas": 1, "accion": "COMPRA EXTRA — 1 OZ (caída fuerte)", "coste_estimado": round(precio, 2),
                           "detalle": f"Cupo del mes ya cubierto; score {puntuacion}/19 excepcional. Solo si tu presupuesto lo permite."})
            return accion
        accion.update({"onzas": 0, "accion": "ESPERAR — CUPO DEL MES CUBIERTO", "coste_estimado": 0.0,
                       "detalle": f"Ya compraste {cupo['hechas']:g} oz este mes; extra solo con score ≥ {self.cfg.get('dca_score_extra', 14)}."})
        return accion

    def alertar_compra_mes_limite(self, mejor_fisico, precio_eur, cartera):
        """Si llega el día límite sin haber comprado el cupo del mes, avisa una vez al día."""
        if not self._dca_activo():
            return False
        cupo = self.estado_cupo_dca(cartera)
        if cupo["pendiente"] <= 0 or not cupo["en_limite"]:
            return False
        clave = f"limite_{datetime.now():%Y-%m-%d}"
        if self._ya_alertado(clave):
            return False
        # Reutiliza los frenos físicos (prima de bloqueo, score físico, consistencia) con score "infinito".
        accion = self.decidir_accion_lingote_1oz(99, mejor_fisico)
        if int(accion.get("onzas", 0) or 0) > 0:
            n = max(1, int(round(cupo["pendiente"])))
            precio = float(accion.get("precio_lingote") or 0)
            condicion = " (confirma precio)" if "CONFIRMA" in str(accion.get("accion")) else ""
            accion.update({"onzas": n, "accion": f"COMPRA DEL MES — {n} OZ (fecha límite){condicion}",
                           "coste_estimado": round(precio * n, 2)})
        accion, lim_txt = self.aplicar_limites_cartera(accion, cartera)
        e = self._tg_escape
        fis = mejor_fisico or {}
        fis_txt = (f"{e(fis.get('site'))} · {e(fis.get('brand'))} · <b>{e(self.texto_coste_total(fis))}</b> "
                   f"(prima {fis.get('premium_pct') or 0:.2f}%) · {e(self.texto_envio(fis))}\n🔗 {e(fis.get('url'))}") if fis.get("sell_price") else "Sin precio físico fiable ahora mismo"
        msg = (f"📅 <b>TOCA LA COMPRA DEL MES</b> — {datetime.now():%d/%m %H:%M}\n\n"
               f"Cupo {cupo['hechas']:g}/{cupo['cupo']:g} oz y ya es día {datetime.now().day} (límite {cupo['dia_limite']}). "
               f"No ha habido señal este mes: se compra igualmente, esperar sale más caro que elegir mal el día.\n\n"
               f"🧱 Acción: <b>{e(accion.get('accion'))}</b>\n💡 {e(accion.get('detalle', ''))}\n"
               f"🏪 {fis_txt}\n"
               + (f"🥇 <b>Dónde comprar</b>:\n{self.texto_top_tiendas(getattr(self, '_ofertas_actuales', []))}\n"
                  if getattr(self, "_ofertas_actuales", None) else "")
               + f"💼 Límites: {e(lim_txt)}\n\n"
                 f"Cuando compres: <code>/compra 1 PRECIO TIENDA</code>")
        ok = self.enviar_telegram(self._limpiar_html_telegram(msg))
        if ok:
            self._marcar_alertado(clave)
        return ok

    def aplicar_limites_cartera(self, accion, cartera):
        """Recorta la acción para respetar tus límites. Nunca aumenta onzas."""
        accion = dict(accion)
        onzas = int(accion.get("onzas", 0) or 0)
        if onzas <= 0:
            return accion, "sin efecto"
        precio = float(accion.get("precio_lingote") or 0)
        motivos = []

        dias_min = self.cfg.get("dias_min_entre_compras")
        dias = cartera.get("dias_desde_ultima")
        if dias_min and dias is not None and dias < dias_min:
            accion.update({"onzas": 0, "accion": "ESPERAR — COMPRA RECIENTE", "conviccion": "LÍMITE",
                           "coste_estimado": 0.0,
                           "detalle": f"Compraste hace {dias} día(s); mínimo entre compras: {dias_min}."})
            return accion, f"bloqueado: compra hace {dias}d (< {dias_min}d)"

        max_mes = self.cfg.get("max_onzas_mes")
        if max_mes is not None:
            disponible = max(0, int(max_mes - cartera.get("onzas_mes", 0)))
            if onzas > disponible:
                onzas = disponible
                motivos.append(f"máx. {max_mes} oz/mes (llevas {cartera.get('onzas_mes', 0):g})")

        max_total = self.cfg.get("max_onzas_total")
        if max_total is not None:
            disponible = max(0, int(max_total - cartera.get("onzas", 0)))
            if onzas > disponible:
                onzas = disponible
                motivos.append(f"máx. {max_total} oz en total (tienes {cartera.get('onzas', 0):g})")

        presupuesto = self.cfg.get("presupuesto_total_eur")
        if presupuesto is not None and precio > 0:
            restante = presupuesto - cartera.get("invertido", 0)
            disponible = max(0, int(restante // precio))
            if onzas > disponible:
                onzas = disponible
                motivos.append(f"presupuesto restante {max(restante, 0):,.0f}€")

        if not motivos:
            return accion, "dentro de límites"

        if onzas == 0:
            accion.update({"onzas": 0, "accion": "ESPERAR — LÍMITE ALCANZADO", "conviccion": "LÍMITE",
                           "coste_estimado": 0.0, "detalle": "Señal válida, pero " + "; ".join(motivos) + "."})
        else:
            accion.update({"onzas": onzas, "accion": f"COMPRAR {onzas} OZ",
                           "coste_estimado": round(precio * onzas, 2)})
            accion["detalle"] = f"{accion.get('detalle', '')} Recortado por: {'; '.join(motivos)}.".strip()
        return accion, "recorte: " + "; ".join(motivos)

    def texto_cartera(self, cartera):
        if not cartera or cartera.get("onzas", 0) <= 0:
            return "Sin compras registradas (apúntalas con /compra en Telegram o --compra)"
        partes = [f"{cartera['onzas']:g} oz", f"coste medio {cartera['coste_medio']:,.0f} €/oz",
                  f"este mes {cartera['onzas_mes']:g}/{self.cfg.get('max_onzas_mes', '∞')} oz"]
        if cartera.get("resultado_pct") is not None:
            partes.append(f"valor recompra {cartera['valor_recompra']:,.0f}€ ({cartera['resultado_pct']:+.1f}%)")
        if cartera.get("dias_desde_ultima") is not None:
            partes.append(f"última hace {cartera['dias_desde_ultima']}d")
        return " | ".join(partes)

    # ──────────────────────────────────────────────────────
    # PRIMA FÍSICA: ¿ESTÁ BARATA RESPECTO A SU HISTÓRICO?
    # ──────────────────────────────────────────────────────
    def percentil_prima(self, mejor_fisico):
        """Compara la mejor prima actual con la mejor prima de cada ejecución de los últimos N días."""
        if not mejor_fisico or mejor_fisico.get("premium_pct") is None:
            return None
        path = self.cfg.get("physical_history_file")
        if not path or not os.path.exists(path):
            return None
        try:
            h = pd.read_csv(path)
            h["ts"] = pd.to_datetime(h["timestamp"], errors="coerce")
            h["premium_pct"] = pd.to_numeric(h["premium_pct"], errors="coerce")
            dias = int(self.cfg.get("prima_barata_ventana_dias", 30))
            h = h[(h["ts"] >= datetime.now() - timedelta(days=dias)) & h["premium_pct"].notna()]
            # Las ofertas agotadas (guardadas antes del filtro de stock) tienen primas que no se podían
            # pagar: si entran, la "mejor prima" histórica sale artificialmente baja.
            texto = (h.get("product", pd.Series("", index=h.index)).fillna("").astype(str) + " "
                     + h.get("status", pd.Series("", index=h.index)).fillna("").astype(str))
            sin_stock = texto.apply(self._detectar_sin_stock) | texto.str.lower().str.contains("sin stock en la web")
            h = h[~sin_stock]
            por_ejecucion = h.groupby("timestamp")["premium_pct"].min()
        except Exception as e:
            print(f"⚠️ Percentil prima: {e}")
            return None
        n = len(por_ejecucion)
        actual = float(mejor_fisico["premium_pct"])
        info = {"n": n, "actual": actual, "dias": dias,
                "mediana": float(por_ejecucion.median()) if n else None, "percentil": None}
        if n >= int(self.cfg.get("prima_barata_min_ejecuciones", 24)):
            info["percentil"] = float((por_ejecucion < actual).mean() * 100)
        return info

    def texto_percentil_prima(self, info):
        if not info:
            return "sin histórico"
        if info["percentil"] is None:
            return f"histórico insuficiente ({info['n']}/{self.cfg.get('prima_barata_min_ejecuciones', 24)} ejecuciones)"
        return (f"percentil {info['percentil']:.0f} de {info['dias']}d "
                f"(mediana {info['mediana']:.2f}%, {info['n']} ejecuciones)")

    def alertar_prima_barata(self, mejor_fisico, info, precio_eur, cartera):
        """Alerta independiente del técnico: una tienda está excepcionalmente barata hoy."""
        if not self.cfg.get("alerta_prima_barata", True):
            return False
        if not info or info["percentil"] is None or not mejor_fisico:
            return False
        if info["percentil"] > float(self.cfg.get("prima_barata_percentil", 10)):
            return False
        if info["actual"] > float(self.cfg.get("prima_maxima_normal_pct", 7.5)):
            return False
        if not mejor_fisico.get("consistency_ok"):
            return False  # no alertar por un scraping puntual
        clave = f"prima_{datetime.now():%Y-%m-%d}_{mejor_fisico.get('site')}_{mejor_fisico.get('brand')}"
        if self._ya_alertado(clave):
            return False

        esc_ = self._tg_escape
        ahorro = (info["mediana"] - info["actual"]) / 100 * precio_eur if (precio_eur and info["mediana"]) else None
        accion = {"onzas": 1, "accion": "COMPRAR 1 OZ", "precio_lingote": mejor_fisico.get("sell_price"),
                  "coste_estimado": mejor_fisico.get("sell_price")}
        accion, txt_lim = self.aplicar_limites_cartera(accion, cartera)
        msg = f"""
💎 <b>PRIMA FÍSICA BARATA — {datetime.now():%d/%m/%Y %H:%M}</b>

🏬 {esc_(mejor_fisico.get('site'))} · {esc_(mejor_fisico.get('brand'))}
💶 Precio web: {mejor_fisico.get('sell_price'):,.2f}€ → <b>{esc_(self.texto_coste_total(mejor_fisico))}</b>
📌 Prima: <b>{info['actual']:.2f}%</b> — {esc_(self.texto_percentil_prima(info))}
{f"💰 Ahorro vs prima mediana: ~<b>{ahorro:,.0f}€</b>/oz" if ahorro and ahorro > 0 else ""}
🧪 Consistencia: {esc_(mejor_fisico.get('consistency_detail'))}

Esto NO es una señal técnica: dice dónde es barato comprar, no si es buen momento.
🥇 Alternativas:
{self.texto_top_tiendas(getattr(self, '_ofertas_actuales', []))}
Límites de cartera: <b>{esc_(txt_lim)}</b> → {esc_(accion.get('accion'))}
💼 {esc_(self.texto_cartera(cartera))}
🔗 {esc_(mejor_fisico.get('url'))}
"""
        ok = self.enviar_telegram(self._limpiar_html_telegram(msg.strip()))
        if ok:
            self._marcar_alertado(clave)
        return ok

    # ──────────────────────────────────────────────────────
    # SALUD: FALLOS SEGUIDOS Y "SIGO VIVO"
    # ──────────────────────────────────────────────────────
    def _registrar_resultado(self, componente, ok, detalle=""):
        """Avisa por Telegram cuando un componente falla N veces seguidas, y cuando se recupera."""
        umbral = int(self.cfg.get("fallos_para_aviso", 3))
        n = self.fallos.get(componente, 0)
        if ok:
            if n >= umbral:
                self.enviar_telegram(f"✅ <b>{componente}</b> recuperado tras {n} fallos seguidos.")
            if n:
                self.fallos[componente] = 0
                self._guardar_estado()
            return
        n += 1
        self.fallos[componente] = n
        self._guardar_estado()
        if n == umbral:
            self.enviar_telegram(self._limpiar_html_telegram(
                f"🚨 <b>Monitor oro: {componente} falla {n} veces seguidas</b>\n{self._tg_escape(detalle)}"))

    def heartbeat(self):
        """Mensaje diario para saber que el monitor sigue vivo."""
        e = self.ultimo_estado or {}
        cartera = self.estado_cartera(e.get("precio_eur"))
        if e:
            fis = e.get("mejor_fisico") or {}
            fis_txt = (f"{self._tg_escape(fis.get('site'))} {fis.get('sell_price', 0):,.2f}€ "
                       f"(prima {fis.get('premium_pct', 0):.2f}%)") if fis.get("sell_price") else "N/D"
            cuerpo = (f"🕐 Último chequeo: {e['hora']}\n"
                      f"💰 ${e['precio']:,.0f} ({e.get('precio_eur') or 0:,.0f} €/oz) · caída {e['caida']:+.2f}%\n"
                      f"🏆 Score {e['score']}/19 · acción: <b>{self._tg_escape(e['accion'])}</b>\n"
                      f"🏪 Mejor físico: {fis_txt} · {self._tg_escape(e.get('prima_percentil_txt', ''))}")
        else:
            cuerpo = "Sin chequeos completos todavía (¿mercado cerrado o error de datos?)"
        fallos = ", ".join(f"{k}: {v}" for k, v in self.fallos.items() if v) or "ninguno"
        msg = (f"💓 <b>Monitor oro activo</b> — {datetime.now():%d/%m %H:%M}\n\n{cuerpo}\n"
               f"💼 {self._tg_escape(self.texto_cartera(cartera))}\n⚠️ Fallos seguidos: {fallos}")
        self.enviar_telegram(self._limpiar_html_telegram(msg))

    # ──────────────────────────────────────────────────────
    # REPORTE SEMANAL
    # ──────────────────────────────────────────────────────
    def reporte_semanal(self):
        try:
            df = pd.read_csv(self.cfg["log_file"])
            df["fecha"] = pd.to_datetime(df["fecha"], errors="coerce")
            df = df[df["fecha"] >= datetime.now() - timedelta(days=7)]
            comprado = df["comprado"].astype(str).str.lower().isin(["true", "1", "si", "sí"]).sum()
            if df.empty:
                cuerpo = "• Sin alertas en los últimos 7 días"
            else:
                cuerpo = (
                    f"• Alertas: {len(df)}\n"
                    f"• Puntuación media: {df['puntuacion'].mean():.1f}/19\n"
                    f"• Precio medio alerta: {df['precio_eur'].mean():.0f} €/oz\n"
                    f"• Mejor entrada: {df['precio_eur'].min():.0f} €/oz\n"
                    f"• Compras marcadas en log: {comprado}"
                )
            cuerpo += f"\n\n💼 {self._tg_escape(self.texto_cartera(self.estado_cartera()))}"
            msg = f"""
📊 <b>RESUMEN SEMANAL DCA ORO</b>
📅 {datetime.now().strftime('%d/%m/%Y')} (últimos 7 días)

{cuerpo}

🔗 <a href="https://www.tradingview.com/chart/?symbol=TVC:GOLD">TradingView XAUUSD</a>
"""
            self.enviar_telegram(msg.strip())
        except Exception as e:
            print(f"❌ Reporte semanal: {e}")

    # ──────────────────────────────────────────────────────
    # INICIO
    # ──────────────────────────────────────────────────────
    def iniciar(self):
        if schedule is None:
            raise SystemExit("Falta el paquete 'schedule': pip install schedule")
        self.chequear()
        schedule.every(self.cfg["frecuencia_min"]).minutes.do(self.chequear)
        schedule.every().monday.at("09:00").do(self.reporte_semanal)
        if self.cfg.get("heartbeat_hora"):
            schedule.every().day.at(self.cfg["heartbeat_hora"]).do(self.heartbeat)
        if self.cfg.get("telegram_al_arrancar", True):
            estado_mercado = "abierto" if self.mercado_abierto() else "cerrado (esperando apertura)"
            self.enviar_telegram(
                f"🟢 <b>Monitor oro arrancado</b> — {datetime.now():%d/%m %H:%M}\n"
                f"Mercado {estado_mercado} · chequeo cada {self.cfg['frecuencia_min']} min · "
                f"'sigo vivo' diario a las {self.cfg.get('heartbeat_hora') or 'off'}")
        if self.cfg.get("telegram_token") and not self._token_valido():
            print("❌ TELEGRAM_TOKEN_ORO no tiene formato válido (debe ser 1234567890:AAF…). "
                  "Revisa ~/.zshrc y ejecuta --test-telegram. Comandos de Telegram desactivados.")
            self._tg_comandos_desactivados = True
        self.inicializar_comandos_telegram()
        if self._telegram_activo():
            print("📱 Comandos de Telegram activos: /ayuda en tu chat con el bot")
        print(f"\n⏰ Scheduler activo — Ctrl+C para detener")
        while True:
            schedule.run_pending()
            # Espera hasta 50 s escuchando comandos de Telegram (o duerme si están desactivados)
            self.procesar_comandos_telegram(timeout=50)


# ══════════════════════════════════════════════════════════
# PUNTO DE ENTRADA
# ══════════════════════════════════════════════════════════
def _cli():
    import argparse
    ap = argparse.ArgumentParser(description="Monitor DCA oro físico 1 oz")
    ap.add_argument("--compra", nargs="+", metavar="ARG",
                    help='Apunta una compra real: ONZAS PRECIO_OZ_EUR [TIENDA] [MARCA] [NOTA]')
    ap.add_argument("--fecha", help="Fecha de la compra (YYYY-MM-DD[ HH:MM]); por defecto ahora")
    ap.add_argument("--cartera", action="store_true", help="Muestra tu cartera y límites y sale")
    ap.add_argument("--borrar-ultima-compra", action="store_true", help="Deshace la última compra apuntada")
    ap.add_argument("--una-vez", action="store_true", help="Un solo chequeo y salir (para launchd/cron)")
    ap.add_argument("--heartbeat", action="store_true", help="Envía el mensaje 'sigo vivo' y sale")
    ap.add_argument("--test-telegram", action="store_true", help="Diagnostica y envía un mensaje de prueba")
    ap.add_argument("--tiendas", action="store_true", help="Diagnóstico tienda a tienda (por qué da o no precio)")
    args = ap.parse_args()

    silencioso = bool(args.compra or args.cartera or args.borrar_ultima_compra or args.test_telegram or args.tiendas)
    monitor = GoldDCAMonitorV2(CONFIG, verbose=not silencioso)

    if args.tiendas:
        eurusd = monitor.obtener_tipo_cambio()
        df = monitor.obtener_datos_diarios()
        ref = float(df["Close"].iloc[-1]) / eurusd if (df is not None and eurusd) else None
        print(f"Referencia: {ref:,.2f} €/oz" if ref else "Referencia: N/D")
        print(f"Revisando {len(monitor._tiendas_activas())} tiendas (1-2 min)…\n", flush=True)
        monitor.diagnosticar_tiendas(ref, al_terminar_tienda=lambda l: print(" " * 60 + "\r" + l, flush=True))
        print("\nListo. Pega esta salida para ajustar las tiendas que fallen.")
        return

    if args.test_telegram:
        cfg = monitor.cfg
        tok, chat = cfg.get("telegram_token"), cfg.get("telegram_chat_id")
        print(f"GOLD_DCA_DEBUG      : {'true  ← en debug NO se envía nada' if cfg['debug'] else 'false (OK)'}")
        if tok:
            formato = "formato OK" if monitor._token_valido() else "⚠️ FORMATO INVÁLIDO: debe ser 1234567890:AAF… (¿falta el número y ':' del principio?)"
            print(f"TELEGRAM_TOKEN_ORO  : definido ({tok[:4]}…, {len(tok)} caracteres) — {formato}")
        else:
            print("TELEGRAM_TOKEN_ORO  : NO DEFINIDO en esta terminal")
        print(f"TELEGRAM_CHAT_ID_ORO: {chat if chat else 'NO DEFINIDO en esta terminal'}")
        if tok:
            try:
                r = requests.get(f"https://api.telegram.org/bot{tok}/getMe", timeout=10)
                print(f"Token válido        : {'sí, bot @' + r.json()['result']['username'] if r.ok else 'NO — Telegram no reconoce el token (' + str(r.status_code) + ')'}")
            except Exception as e:
                print(f"Token válido        : no se pudo comprobar ({monitor._ocultar_token(e)})")
        if cfg["debug"]:
            print("\n→ Ejecuta:  export GOLD_DCA_DEBUG=false   y vuelve a probar.")
            return
        ok = monitor.enviar_telegram(f"🧪 Prueba monitor oro — {datetime.now():%d/%m/%Y %H:%M}")
        if not ok and tok and chat:
            print("→ Si dice 'chat not found': abre tu bot en Telegram y pulsa Iniciar, o revisa el chat_id.")
        return

    if args.borrar_ultima_compra:
        fila = monitor.borrar_ultima_compra()
        if fila:
            print(f"🗑️  Borrada: {fila.get('fecha')} | {fila.get('onzas')} oz × {fila.get('precio_oz_eur')}€ | "
                  f"{fila.get('tienda')} {fila.get('marca')}")
        else:
            print("No hay compras registradas.")
        print(f"💼 {monitor.texto_cartera(monitor.estado_cartera())}")
        return

    if args.compra:
        if len(args.compra) < 2:
            ap.error("--compra necesita al menos ONZAS y PRECIO_OZ_EUR, p.ej. --compra 1 3967.06 Andorrano")
        onzas = float(args.compra[0])
        precio = float(args.compra[1].replace(".", "").replace(",", ".")) if "," in args.compra[1] else float(args.compra[1])
        tienda = args.compra[2] if len(args.compra) > 2 else ""
        marca = args.compra[3] if len(args.compra) > 3 else ""
        nota = " ".join(args.compra[4:]) if len(args.compra) > 4 else ""
        fila = monitor.registrar_compra(onzas, precio, tienda, marca, nota, args.fecha)
        print(f"🧾 Compra registrada: {fila['onzas']:g} oz × {fila['precio_oz_eur']:,.2f}€ = {fila['total_eur']:,.2f}€ "
              f"({tienda} {marca}) → {monitor.cfg['compras_file']}")
        print(f"💼 {monitor.texto_cartera(monitor.estado_cartera())}")
        return

    if args.cartera:
        precio_eur = None
        eurusd = monitor.obtener_tipo_cambio()
        df = monitor.obtener_datos_diarios()
        if df is not None and eurusd:
            precio_eur = float(df["Close"].iloc[-1]) / eurusd
        path = monitor.cfg["compras_file"]
        if os.path.exists(path):
            df_c = pd.read_csv(path)
            if not df_c.empty:
                print(df_c.to_string(index=False))
        print(f"💼 {monitor.texto_cartera(monitor.estado_cartera(precio_eur))}")
        return

    if args.heartbeat:
        monitor.chequear()
        monitor.heartbeat()
        return

    if args.una_vez:
        monitor.chequear()
        return

    monitor.iniciar()


if __name__ == "__main__":
    _cli()