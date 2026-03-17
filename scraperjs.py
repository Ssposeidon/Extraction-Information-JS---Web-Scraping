"""
playwright_scraper.py
=====================
Scraper profesional con Playwright — listo para proyectos freelance.

Funcionalidades:
  - Espera inteligente de elementos JavaScript
  - Manejo de paginación automática
  - Rotación de User-Agent
  - Reintentos con backoff exponencial
  - Extracción estructurada a JSON / CSV
  - Modo headless o con navegador visible
  - Soporte para autenticación básica
  - Capturas de pantalla en caso de error
  - Logging detallado
"""

import json
import csv
import time
import random
import logging
from pathlib import Path
from dataclasses import dataclass, field, asdict
from typing import Optional

from playwright.sync_api import sync_playwright, Page, Browser, TimeoutError as PWTimeout

# ──────────────────────────────────────────────
# Configuración de logging
# ──────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)


# ──────────────────────────────────────────────
# Configuración global del scraper
# ──────────────────────────────────────────────
@dataclass
class ScraperConfig:
    headless: bool = True               # False para ver el navegador
    timeout: int = 30_000               # ms — tiempo máximo por acción
    retries: int = 3                    # reintentos ante error
    delay_min: float = 1.0              # pausa mínima entre requests (seg)
    delay_max: float = 3.0              # pausa máxima entre requests (seg)
    screenshot_on_error: bool = True    # captura PNG si algo falla
    output_dir: str = "output"          # carpeta de salida
    proxy: Optional[str] = None         # "http://user:pass@host:port"


# ──────────────────────────────────────────────
# Modelo de dato (ajusta los campos a tu proyecto)
# ──────────────────────────────────────────────
@dataclass
class ScrapedItem:
    url: str = ""
    title: str = ""
    description: str = ""
    price: str = ""
    image_url: str = ""
    extra: dict = field(default_factory=dict)


# ──────────────────────────────────────────────
# Utilidades
# ──────────────────────────────────────────────
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.3 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
]


def random_delay(cfg: ScraperConfig) -> None:
    """Pausa aleatoria para imitar comportamiento humano."""
    t = random.uniform(cfg.delay_min, cfg.delay_max)
    log.debug(f"Esperando {t:.1f}s …")
    time.sleep(t)


def safe_text(page: Page, selector: str, default: str = "") -> str:
    """Extrae texto de un selector sin lanzar excepción si no existe."""
    try:
        el = page.query_selector(selector)
        return el.inner_text().strip() if el else default
    except Exception:
        return default


def safe_attr(page: Page, selector: str, attr: str, default: str = "") -> str:
    """Extrae un atributo HTML de forma segura."""
    try:
        el = page.query_selector(selector)
        return el.get_attribute(attr) or default if el else default
    except Exception:
        return default


# ──────────────────────────────────────────────
# Clase principal
# ──────────────────────────────────────────────
class PlaywrightScraper:
    def __init__(self, config: ScraperConfig | None = None):
        self.cfg = config or ScraperConfig()
        self.results: list[ScrapedItem] = []
        Path(self.cfg.output_dir).mkdir(parents=True, exist_ok=True)

    # ── Lanzar navegador ──────────────────────
    def _launch(self, playwright):
        launch_opts = {"headless": self.cfg.headless}
        if self.cfg.proxy:
            launch_opts["proxy"] = {"server": self.cfg.proxy}
        return playwright.chromium.launch(**launch_opts)

    def _new_page(self, browser: Browser) -> Page:
        ctx = browser.new_context(
            user_agent=random.choice(USER_AGENTS),
            viewport={"width": 1280, "height": 800},
            locale="es-ES",
        )
        page = ctx.new_page()
        page.set_default_timeout(self.cfg.timeout)
        return page

    # ── Navegar con reintentos ────────────────
    def _goto(self, page: Page, url: str) -> bool:
        for attempt in range(1, self.cfg.retries + 1):
            try:
                log.info(f"[{attempt}/{self.cfg.retries}] → {url}")
                page.goto(url, wait_until="networkidle")
                return True
            except PWTimeout:
                log.warning(f"Timeout en {url} (intento {attempt})")
                if self.cfg.screenshot_on_error:
                    path = f"{self.cfg.output_dir}/error_{int(time.time())}.png"
                    page.screenshot(path=path)
                    log.info(f"Screenshot guardado: {path}")
                time.sleep(2 ** attempt)   # backoff exponencial
        return False

    # ── Extraer datos de UNA página ──────────
    def _extract(self, page: Page, url: str) -> ScrapedItem:
        """
        *** PERSONALIZA ESTE MÉTODO para cada proyecto ***
        Aquí defines qué selectores usar según el sitio objetivo.
        """
        item = ScrapedItem(url=url)

        # Esperar a que cargue el contenido JS dinámico
        try:
            page.wait_for_selector("h1", timeout=10_000)
        except PWTimeout:
            log.warning("No se encontró <h1> — el sitio puede bloquear bots.")

        item.title       = safe_text(page, "h1")
        item.description = safe_text(page, "meta[name='description']") \
                           or safe_attr(page, "meta[name='description']", "content")
        item.price       = safe_text(page, "[class*='price']")
        item.image_url   = safe_attr(page, "og:image, meta[property='og:image']", "content") \
                           or safe_attr(page, "img", "src")

        # Ejemplo: extraer datos de tabla dinámica cargada por JS
        rows = page.query_selector_all("table tbody tr")
        if rows:
            item.extra["table_rows"] = [
                [td.inner_text() for td in row.query_selector_all("td")]
                for row in rows[:10]   # limitar a 10 filas
            ]

        return item

    def _get_next_url(self, page: Page) -> Optional[str]:
        """
        Devuelve la URL de la siguiente página o None si no existe.
        Ajusta el selector al sitio objetivo.
        """
        try:
            next_btn = page.query_selector("a[aria-label='Next'], a.next, [rel='next']")
            if next_btn:
                href = next_btn.get_attribute("href")
                if href and not href.startswith("http"):
                    base = page.url.rsplit("/", 1)[0]
                    href = f"{base}/{href.lstrip('/')}"
                return href
        except Exception:
            pass
        return None

    def _scroll_to_bottom(self, page: Page, max_scrolls: int = 10) -> None:
        """Útil para feeds/Instagram-like que cargan al hacer scroll."""
        prev_height = 0
        for _ in range(max_scrolls):
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            time.sleep(1.5)
            new_height = page.evaluate("document.body.scrollHeight")
            if new_height == prev_height:
                break
            prev_height = new_height

    def scrape_url(self, url: str) -> ScrapedItem | None:
        with sync_playwright() as p:
            browser = self._launch(p)
            page = self._new_page(browser)
            try:
                if not self._goto(page, url):
                    return None
                random_delay(self.cfg)
                item = self._extract(page, url)
                self.results.append(item)
                log.info(f"✓ Extraído: {item.title or url}")
                return item
            finally:
                browser.close()

    def scrape_paginated(self, start_url: str, max_pages: int = 5) -> list[ScrapedItem]:
        collected = []
        with sync_playwright() as p:
            browser = self._launch(p)
            page = self._new_page(browser)
            current_url = start_url
            pages_visited = 0

            try:
                while current_url and pages_visited < max_pages:
                    if not self._goto(page, current_url):
                        break

                    random_delay(self.cfg)
                    item = self._extract(page, current_url)
                    collected.append(item)
                    log.info(f"Página {pages_visited + 1}: {item.title or current_url}")

                    current_url = self._get_next_url(page)
                    pages_visited += 1

            finally:
                browser.close()

        self.results.extend(collected)
        return collected

    def scrape_list(self, urls: list[str]) -> list[ScrapedItem]:
        collected = []
        with sync_playwright() as p:
            browser = self._launch(p)
            page = self._new_page(browser)
            try:
                for url in urls:
                    if not self._goto(page, url):
                        continue
                    random_delay(self.cfg)
                    item = self._extract(page, url)
                    collected.append(item)
                    log.info(f"✓ {item.title or url}")
            finally:
                browser.close()

        self.results.extend(collected)
        return collected

    def to_json(self, filename: str = "results.json") -> str:
        path = f"{self.cfg.output_dir}/{filename}"
        with open(path, "w", encoding="utf-8") as f:
            json.dump([asdict(r) for r in self.results], f, ensure_ascii=False, indent=2)
        log.info(f"JSON guardado: {path} ({len(self.results)} items)")
        return path

    def to_csv(self, filename: str = "results.csv") -> str:
        if not self.results:
            log.warning("Sin resultados para exportar.")
            return ""
        path = f"{self.cfg.output_dir}/{filename}"
        keys = asdict(self.results[0]).keys()
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=keys)
            writer.writeheader()
            for item in self.results:
                row = asdict(item)
                row["extra"] = json.dumps(row["extra"], ensure_ascii=False)
                writer.writerow(row)
        log.info(f"CSV guardado: {path} ({len(self.results)} items)")
        return path


if __name__ == "__main__":
    cfg = ScraperConfig(
        headless=True,
        retries=3,
        delay_min=1.5,
        delay_max=4.0,
        screenshot_on_error=True,
        output_dir="output",
    )

    scraper = PlaywrightScraper(cfg)

    # --- Opción A: una sola URL ---
    scraper.scrape_url("https://books.toscrape.com")

    # --- Opción B: lista de URLs ---
    # urls = ["https://sitio.com/producto/1", "https://sitio.com/producto/2"]
    # scraper.scrape_list(urls)

    # --- Opción C: paginación automática ---
    # scraper.scrape_paginated("https://sitio.com/productos?page=1", max_pages=10)

    # Exportar
    scraper.to_json("results.json")
    scraper.to_csv("results.csv")
