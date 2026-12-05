import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus, urlparse

import feedparser
from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests

STATE_FILE = Path("state.json")
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
ALLOWED_CHAT_ID = int(os.environ["ALLOWED_CHAT_ID"])

# Varsayılan aktif Türkiye fırsat/kupon kaynakları (ekstra ayar gerektirmez)
DEFAULT_TG_CHANNELS = [
    "donanimhabersicakfirsatlar",
    "kuponla",
    "indirimbakanligi",
]
DEFAULT_RSS_FEEDS = [
    "https://forum.donanimarsivi.com/forumlar/Sicakfirsatlar/index.rss",
    "https://techolay.net/sosyal/bolum/sicak-firsatlar.186/index.rss",
]

EXTRA_FEEDS = [u.strip() for u in os.getenv("COUPON_FEEDS", "").split(",") if u.strip()]

NEGATIVE_KEYWORDS = {
    "filtre", "hepa", "başlık", "baslik", "batarya", "pil", "şarj", "sarj",
    "adaptör", "adaptor", "fırça", "firca", "boru", "hortum", "yedek",
    "uyumlu", "kılıf", "kilif", "askı", "aski", "stand", "torba", "bez", "mop ped",
}


# ---------- Durum ve Yardımcılar ----------

def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"last_update_id": 0, "next_id": 1, "products": [], "seen_coupons": []}


def save_state(state: dict) -> None:
    state["seen_coupons"] = state.get("seen_coupons", [])[-600:]
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def fmt_tl(val: float | None) -> str:
    if val is None:
        return "—"
    return f"{val:,.2f} TL".replace(",", "X").replace(".", ",").replace("X", ".")


def parse_turkish_price(price_text) -> float | None:
    if price_text is None:
        return None
    if isinstance(price_text, (int, float)):
        return float(price_text) if price_text > 0 else None
    s = re.sub(r"[^\d.,]", "", str(price_text))
    if not s:
        return None
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".") if re.search(r",\d{1,2}$", s) else s.replace(",", "")
    elif "." in s and re.search(r"\.\d{3}$", s):
        s = s.replace(".", "")
    try:
        val = float(s)
        return val if val > 0 else None
    except ValueError:
        return None


def is_accessory(title: str, query: str) -> bool:
    t_low, q_low = title.lower(), query.lower()
    return any(w in t_low and w not in q_low for w in NEGATIVE_KEYWORDS)


def matches_model_tokens(title: str, query: str) -> bool:
    tokens = [t.lower() for t in re.findall(r"[a-zA-Z]*\d{3,}[a-zA-Z]*", query)]
    if not tokens:
        return True
    compact = re.sub(r"[^a-z0-9]", "", title.lower())
    return all(tok in compact for tok in tokens)


# ---------- Telegram İletişimi ----------

def tg_call(method: str, payload: dict | None = None) -> dict:
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}"
    resp = cffi_requests.post(url, json=payload or {}, timeout=20)
    resp.raise_for_status()
    return resp.json()


def send_tg(text: str) -> None:
    tg_call("sendMessage", {
        "chat_id": ALLOWED_CHAT_ID,
        "text": text[:4000],
        "disable_web_page_preview": True,
    })


# ---------- Link Çözümleme ----------

def resolve_url(session: cffi_requests.Session, url: str) -> str:
    try:
        resp = session.get(url, allow_redirects=True, timeout=15)
        return str(resp.url)
    except Exception:
        return url


def extract_product_info(session: cffi_requests.Session, raw_url: str) -> dict:
    final_url = resolve_url(session, raw_url)
    parsed = urlparse(final_url)
    path = parsed.path.strip("/")
    host = parsed.netloc.lower()
    trendyol_id = None

    if "trendyol.com" in host:
        m = re.search(r"-p-(\d+)", path)
        if m:
            trendyol_id = m.group(1)
        parts = path.split("/")
        slug = re.sub(r"-p-\d+.*$", "", " ".join(parts[:2]))
    elif "hepsiburada.com" in host:
        slug = re.sub(r"-p(m)?-[a-zA-Z0-9]+.*$", "", path.split("/")[-1])
    elif "n11.com" in host:
        slug = re.sub(r"-\d+$", "", path.split("/")[-1])
    elif "akakce.com" in host:
        slug = re.sub(r",?\d+\.html.*$", "", path.split("/")[-1])
    elif "amazon.com.tr" in host:
        parts = path.split("/")
        slug = parts[0] if len(parts) > 1 and parts[1] == "dp" else path
    else:
        slug = path.split("/")[-1]

    cleaned = re.sub(r"[-_/]+", " ", slug).strip()
    tokens = cleaned.split()
    query = " ".join(tokens[:7]) if tokens else raw_url
    keywords = ", ".join(t.lower() for t in tokens[:4] if len(t) > 2)

    return {
        "final_url": final_url,
        "search_query": query,
        "trendyol_id": trendyol_id,
        "keywords": keywords,
    }


# ---------- HTML Fiyat Ayrıştırıcılar ----------

def _extract_prices_from_jsonld(obj) -> list[float]:
    prices = []
    if isinstance(obj, list):
        for el in obj:
            prices.extend(_extract_prices_from_jsonld(el))
    elif isinstance(obj, dict):
        if obj.get("@type") in ("Product", "Offer", "AggregateOffer"):
            for key in ("lowPrice", "price"):
                p = parse_turkish_price(obj.get(key))
                if p:
                    prices.append(p)
        for v in obj.values():
            if isinstance(v, (dict, list)):
                prices.extend(_extract_prices_from_jsonld(v))
    return prices


def _parse_akakce_html(html: str, query: str, ref_price: float | None) -> list[dict]:
    offers = []
    soup = BeautifulSoup(html, "html.parser")
    for li in soup.select("ul#APL li, ul.pl_v9 li"):
        a_tag = li.select_one("a[href]")
        price_tag = li.select_one(".pt_v8, .pt_v9, span[class*='pt_']")
        if not a_tag or not price_tag:
            continue
        title = a_tag.get("title") or a_tag.get_text(" ", strip=True)
        price = parse_turkish_price(price_tag.get_text(" ", strip=True))
        if not price or is_accessory(title, query) or not matches_model_tokens(title, query):
            continue
        if ref_price and price < ref_price * 0.45:
            continue
        href = a_tag["href"]
        link = href if href.startswith("http") else f"https://www.akakce.com{href}"
        offers.append({"store": "Akakçe En Ucuz", "title": title, "price": price, "link": link})
    return offers


def _parse_direct_page_html(html: str, url: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    found_prices = []

    # 1. JSON-LD standart ürün verisi
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
            found_prices.extend(_extract_prices_from_jsonld(data))
        except Exception:
            continue

    # 2. Meta etiketleri
    for prop in ("product:price:amount", "og:price:amount"):
        meta = soup.find("meta", property=prop) or soup.find("meta", attrs={"name": prop})
        if meta and meta.get("content"):
            p = parse_turkish_price(meta["content"])
            if p:
                found_prices.append(p)

    # 3. Türk e-ticaret sitelerinin fiyat alanları (Hepsiburada, n11, Trendyol, Amazon TR)
    selectors = [
        "[data-test-id='price-current-price']",
        "[data-test-id='default-price']",
        ".newPrice ins",
        "input#productDisplayPrice",
        ".prc-dsc",
        "#corePrice_feature_div .a-offscreen",
    ]
    for sel in selectors:
        el = soup.select_one(sel)
        if el:
            raw = el.get("value") or el.get_text(" ", strip=True)
            p = parse_turkish_price(raw)
            if p:
                found_prices.append(p)

    if not found_prices:
        return []

    host = urlparse(url).netloc.replace("www.", "")
    title = soup.title.string.strip() if soup.title and soup.title.string else host
    return [{"store": host, "title": title, "price": min(found_prices), "link": url}]


# ---------- 1. Katman: Hızlı Tarayıcılar ----------

def scan_akakce(session: cffi_requests.Session, query: str, ref_price: float | None) -> list[dict]:
    try:
        url = f"https://www.akakce.com/arama/?q={quote_plus(query)}"
        resp = session.get(url, timeout=15, headers={"Accept-Language": "tr-TR,tr;q=0.9"})
        if resp.status_code == 200:
            return _parse_akakce_html(resp.text, query, ref_price)
    except Exception:
        pass
    return []


def scan_trendyol_search(session: cffi_requests.Session, query: str, ref_price: float | None) -> list[dict]:
    offers = []
    try:
        url = (
            "https://public.trendyol.com/discovery-web-searchgw-service/v2/api/infinite-scroll/sr"
            f"?q={quote_plus(query)}&sst=PRICE_BY_ASC&pi=1"
        )
        resp = session.get(url, timeout=15, headers={"Accept-Language": "tr-TR,tr;q=0.9"})
        if resp.status_code != 200:
            return []
        for item in resp.json().get("result", {}).get("products", [])[:20]:
            title = f"{item.get('brand', {}).get('name', '')} {item.get('name', '')}".strip()
            price_obj = item.get("price", {})
            price = parse_turkish_price(price_obj.get("discountedPrice") or price_obj.get("sellingPrice"))
            if not price or is_accessory(title, query) or not matches_model_tokens(title, query):
                continue
            if ref_price and price < ref_price * 0.45:
                continue
            item_url = item.get("url", "")
            link = f"https://www.trendyol.com{item_url}" if item_url.startswith("/") else item_url
            offers.append({"store": "Trendyol", "title": title, "price": price, "link": link})
    except Exception:
        pass
    return offers


def scan_trendyol_detail(session: cffi_requests.Session, trendyol_id: str, url: str) -> tuple[list[dict], list[str]]:
    if not trendyol_id:
        return [], []
    offers, coupons = [], []
    try:
        api_url = f"https://public.trendyol.com/discovery-web-productgw-service/api/productDetail/{trendyol_id}"
        resp = session.get(api_url, timeout=15, headers={"Accept-Language": "tr-TR,tr;q=0.9"})
        if resp.status_code != 200:
            return [], []
        result = resp.json().get("result", {})
        price_obj = result.get("price", {})
        selling = parse_turkish_price(price_obj.get("sellingPrice", {}).get("value"))
        discounted = parse_turkish_price(price_obj.get("discountedPrice", {}).get("value"))
        best_p = discounted or selling
        if best_p:
            offers.append({"store": "Trendyol (Doğrudan)", "title": result.get("name", ""), "price": best_p, "link": url})
        if selling and discounted and discounted < selling:
            coupons.append(f"Sepette indirim: {fmt_tl(selling)} -> {fmt_tl(discounted)}")
        for promo in result.get("promotions", []):
            if promo.get("name"):
                coupons.append(f"Trendyol Kampanya: {promo['name']}")
    except Exception:
        pass
    return offers, coupons


def scan_direct_fast(session: cffi_requests.Session, url: str) -> list[dict]:
    try:
        resp = session.get(url, timeout=15, headers={"Accept-Language": "tr-TR,tr;q=0.9"})
        if resp.status_code == 200:
            return _parse_direct_page_html(resp.text, url)
    except Exception:
        pass
    return []


# ---------- 2. Katman: Playwright (Gerçek Chrome Yedek Motoru) ----------

def scan_with_playwright(prod: dict) -> list[dict]:
    """Hızlı tarama engellenirse gerçek Chromium açıp sayfayı insan gibi okur."""
    offers = []
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return []

    ref = prod.get("reference_price")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            )
            context = browser.new_context(
                locale="tr-TR",
                viewport={"width": 1366, "height": 768},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
            )
            page = context.new_page()

            # 1) Önce Akakçe aramasını gerçek tarayıcıyla dene
            try:
                ak_url = f"https://www.akakce.com/arama/?q={quote_plus(prod['search_query'])}"
                page.goto(ak_url, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(2500)
                offers.extend(_parse_akakce_html(page.content(), prod["search_query"], ref))
            except Exception:
                pass

            # 2) Eklediğin asıl ürün linkini (Hepsiburada / n11 vb.) gerçek tarayıcıyla oku
            try:
                page.goto(prod["original_url"], wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(3000)
                direct = _parse_direct_page_html(page.content(), prod["original_url"])
                for item in direct:
                    if not (ref and item["price"] < ref * 0.45):
                        item["store"] = f"{item['store']} (Tarayıcı)"
                        offers.append(item)
            except Exception:
                pass

            browser.close()
    except Exception:
        pass

    return offers


def find_best_offers(session: cffi_requests.Session, prod: dict) -> tuple[list[dict], list[str]]:
    all_offers, coupons = [], []
    ref = prod.get("reference_price")

    all_offers.extend(scan_akakce(session, prod["search_query"], ref))
    all_offers.extend(scan_trendyol_search(session, prod["search_query"], ref))

    if prod.get("trendyol_id"):
        ty_offers, ty_coupons = scan_trendyol_detail(session, prod["trendyol_id"], prod["original_url"])
        all_offers.extend(ty_offers)
        coupons.extend(ty_coupons)
    else:
        all_offers.extend(scan_direct_fast(session, prod["original_url"]))

    # Hızlı tarama en az 1 fiyat bulamadıysa (bot engeli varsa) Playwright yedeğini devreye al
    if not all_offers:
        all_offers.extend(scan_with_playwright(prod))

    all_offers.sort(key=lambda x: x["price"])
    return all_offers, coupons


# ---------- Kupon ve Sıcak Fırsat Takibi ----------

def _match_and_notify_coupon(state: dict, seen: set, source_name: str, text: str, link: str) -> None:
    low = text.lower()
    if not any(w in low for w in ("kupon", "kod", "indirim", "tık hızı", "sepette", "fırsat")):
        return

    for prod in state["products"]:
        kws = [k.strip().lower() for k in prod.get("coupon_keywords", "").split(",") if k.strip()]
        if any(kw in low for kw in kws):
            c_hash = hashlib.sha256(f"{source_name}:{prod['id']}:{link}:{text[:80]}".encode()).hexdigest()
            if c_hash not in seen:
                seen.add(c_hash)
                state["seen_coupons"].append(c_hash)
                short_text = re.sub(r"\s+", " ", text).strip()[:280]
                send_tg(
                    f"KUPON / FIRSAT ({source_name})\n"
                    f"Ürün: #{prod['id']} {prod['search_query']}\n\n"
                    f"{short_text}\n\n"
                    f"Link: {link}"
                )


def check_all_coupon_sources(session: cffi_requests.Session, state: dict) -> None:
    if not state["products"]:
        return
    seen = set(state.get("seen_coupons", []))

    # 1) Herkese açık Telegram fırsat kanalları (t.me/s/...)
    for channel in DEFAULT_TG_CHANNELS:
        try:
            resp = session.get(f"https://t.me/s/{channel}", timeout=15)
            if resp.status_code != 200:
                continue
            soup = BeautifulSoup(resp.text, "html.parser")
            for wrap in soup.select(".tgme_widget_message_wrap")[-20:]:
                text_el = wrap.select_one(".tgme_widget_message_text")
                link_el = wrap.select_one("a.tgme_widget_message_date")
                if not text_el:
                    continue
                msg_text = text_el.get_text(" ", strip=True)
                msg_link = link_el["href"] if link_el and link_el.get("href") else f"https://t.me/{channel}"
                _match_and_notify_coupon(state, seen, f"@{channel}", msg_text, msg_link)
        except Exception:
            continue

    # 2) Forum RSS akışları (Donanım Arşivi, Techolay + ekstra RSS'ler)
    for feed_url in DEFAULT_RSS_FEEDS + EXTRA_FEEDS:
        try:
            parsed = feedparser.parse(feed_url)
            source = urlparse(feed_url).netloc.replace("www.", "")
            for entry in parsed.entries[:20]:
                title = entry.get("title", "")
                summary = entry.get("summary", "")
                link = entry.get("link", feed_url)
                _match_and_notify_coupon(state, seen, source, f"{title} {summary}", link)
        except Exception:
            continue


# ---------- Telegram Komutları ----------

def process_telegram_inbox(session: cffi_requests.Session, state: dict) -> None:
    offset = state.get("last_update_id", 0) + 1
    data = tg_call("getUpdates", {"offset": offset, "timeout": 1})
    for upd in data.get("result", []):
        state["last_update_id"] = max(state.get("last_update_id", 0), upd["update_id"])
        msg = upd.get("message") or {}
        if (msg.get("chat") or {}).get("id") != ALLOWED_CHAT_ID:
            continue
        text = (msg.get("text") or "").strip()
        if not text:
            continue

        if text.startswith(("/start", "/yardim")):
            send_tg(
                "Fiyat ve Kupon Takip Botu Aktif\n\n"
                "• Link at (sonuna hedef fiyat yazabilirsin): https://... 15000\n"
                "• /liste — Takip edilen ürünler\n"
                "• /hedef 1 14500 — Hedef fiyat belirle\n"
                "• /sorgu 1 Philips XC8156 10 — Arama adını düzelt\n"
                "• /kupon 1 philips, süpürge, küçük ev aletleri — Kupon kelimelerini ayarla\n"
                "• /sil 1 — Ürünü sil"
            )
        elif text.startswith("/liste"):
            if not state["products"]:
                send_tg("Liste boş. Bir ürün linki göndererek başla.")
            else:
                lines = [
                    f"#{p['id']} | {p['search_query']}\n"
                    f"  Güncel: {fmt_tl(p.get('last_price'))} ({p.get('last_store') or '—'})\n"
                    f"  En Düşük: {fmt_tl(p.get('lowest_price'))} | Hedef: {fmt_tl(p.get('target_price'))}\n"
                    f"  Kupon kelimeleri: {p.get('coupon_keywords') or '—'}"
                    for p in state["products"]
                ]
                send_tg("\n\n".join(lines))
        elif text.startswith("/hedef"):
            parts = text.split()
            if len(parts) >= 3 and parts[1].isdigit():
                pid, price = int(parts[1]), parse_turkish_price(parts[2])
                for p in state["products"]:
                    if p["id"] == pid and price:
                        p["target_price"] = price
                        send_tg(f"#{pid} hedef fiyatı {fmt_tl(price)} yapıldı.")
                        break
        elif text.startswith("/sorgu"):
            parts = text.split(maxsplit=2)
            if len(parts) == 3 and parts[1].isdigit():
                pid = int(parts[1])
                for p in state["products"]:
                    if p["id"] == pid:
                        p["search_query"] = parts[2].strip()
                        send_tg(f"#{pid} arama metni '{p['search_query']}' yapıldı.")
                        break
        elif text.startswith("/kupon"):
            parts = text.split(maxsplit=2)
            if len(parts) == 3 and parts[1].isdigit():
                pid = int(parts[1])
                for p in state["products"]:
                    if p["id"] 
