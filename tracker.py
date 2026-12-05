import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlparse

import feedparser
from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests

STATE_FILE = Path("state.json")
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
ALLOWED_CHAT_ID = int(os.environ["ALLOWED_CHAT_ID"])

# Varsayilan aktif Turkiye firsat/kupon kaynaklari (ekstra ayar gerektirmez)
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

TR_HEADERS = {
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.5",
}
TR_COOKIES = {
    "countryCode": "TR",
    "storefrontId": "1",
    "language": "tr",
}

SOCIAL_BOT_AGENTS = [
    "TelegramBot (like TwitterBot)",
    "WhatsApp/2.23.20.0",
    "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
]

BAD_TITLE_PHRASES = (
    "select country",
    "country selection",
    "just a moment",
    "access denied",
    "attention required",
    "robot",
    "captcha",
    "403 forbidden",
    "404 not found",
    "page not found",
    "sayfa bulunamadı",
    "giriş yap",
)

BAD_SLUGS = {
    "en select country", "select country", "country", "login", "giris",
    "uyelik", "sepet", "home", "index", "tr", "en", "trendyol", "hepsiburada", "",
}

NEGATIVE_KEYWORDS = {
    "filtre", "hepa", "başlık", "baslik", "batarya", "pil", "şarj", "sarj",
    "adaptör", "adaptor", "fırça", "firca", "boru", "hortum", "yedek",
    "uyumlu", "kılıf", "kilif", "askı", "aski", "stand", "torba", "bez", "mop ped",
}


# ---------- Durum ve Yardimcilar ----------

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
    # Sorguda 3+ haneli model kodu varsa (orn: XC8156, 8156) baslikta gecmesini zorunlu tut
    tokens = [t.lower() for t in re.findall(r"[a-zA-Z]*\d{3,}[a-zA-Z]*", query)]
    compact = re.sub(r"[^a-z0-9]", "", title.lower())
    if tokens and not all(tok in compact for tok in tokens):
        return False

    # Marka adinin (ilk kelime, 3+ harf) baslikta gecmesini kontrol et
    words = [w.lower() for w in re.findall(r"[a-zA-ZğüşöçıİĞÜŞÖÇ]+", query) if len(w) >= 3]
    if words:
        brand = words[0]
        if brand not in title.lower():
            return False
    return True


def is_gibberish_query(text: str) -> bool:
    """'25l4ri4o 25q1bx32' gibi kisa link hash kodlarini urun adi sanmayi engeller."""
    s = text.strip().lower()
    if not s or s in BAD_SLUGS:
        return True
    if any(bad in s for bad in BAD_TITLE_PHRASES):
        return True
    tokens = s.split()
    if not tokens:
        return True
    # Tum kelimeler hem harf hem rakam iceren rastgele kisa kodlar gibiyse reddet
    alnum_mixed = [t for t in tokens if re.search(r"[a-z]", t) and re.search(r"\d", t)]
    if len(alnum_mixed) == len(tokens):
        return True
    return False


def clean_product_title(raw_title: str) -> str:
    """og:title / sayfa basligindan magaza eklerini temizleyip net arama metni uretir."""
    if not raw_title:
        return ""
    s = raw_title.strip()
    if any(bad in s.lower() for bad in BAD_TITLE_PHRASES):
        return ""

    # Magaza son eklerini temizle
    suffix_patterns = [
        r"\s*[-|•]\s*Fiyat[ıi].*$",
        r"\s*[-|•]\s*Trendyol.*$",
        r"\s*[-|•]\s*Hepsiburada.*$",
        r"\s*[-|•]\s*n11\.?com?.*$",
        r"\s*[:|\-]\s*Amazon\.com\.tr.*$",
        r"\s*[-|•]\s*Akakçe.*$",
        r"Trendyol['’]?a\s+özel.*$",
        r"En\s+Ucuz\s+Fiyatları.*$",
    ]
    for pat in suffix_patterns:
        s = re.sub(pat, "", s, flags=re.IGNORECASE)

    s = re.sub(r"[^\w\s/\-ğüşöçıİĞÜŞÖÇ+]", " ", s)
    s = re.sub(r"\s+-\s+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    tokens = s.split()
    return " ".join(tokens[:10]) if len(tokens) >= 2 else ""


def clean_share_text(text: str, raw_url: str) -> str:
    """Trendyol/HB paylas metninden urun adini temizleyerek cikarir."""
    cleaned = text.replace(raw_url, " ")
    noise_patterns = [
        r"trendyol['’]?a\s+özel\s+indirimli\s+fiyatla\s+satın\s+alın!?",
        r"trendyol['’]?da\s+seni\s+bekliyor!?",
        r"hepsiburada['’]?da\s+keşfet!?",
        r"fiyatı,?\s*yorumları.*",
        r"https?://\S+",
        r"\b\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{2})?\s*(?:tl|₺)\b",
    ]
    for pat in noise_patterns:
        cleaned = re.sub(pat, " ", cleaned, flags=re.IGNORECASE)
    return clean_product_title(cleaned)


# ---------- Telegram Iletisimi ----------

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


# ---------- Link Cozumleme (Telegram Onizleme Botu + Yurt Disi Korumasi) ----------

def _is_country_redirect(url: str) -> bool:
    low = url.lower()
    return any(x in low for x in ("select-country", "/en/select", "country-selection"))


def _extract_nested_url(url: str) -> str | None:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    for key in ("url", "redirect", "returnUrl", "deep_link", "target", "link"):
        vals = qs.get(key)
        if vals:
            cand = unquote(vals[0])
            if cand.startswith("http"):
                return cand
            if cand.startswith("/") and "trendyol.com" in parsed.netloc.lower():
                return f"https://www.trendyol.com{cand}"
    return None


def fetch_social_preview_metadata(raw_url: str) -> dict:
    """
    Telegram'in kendi link onizleme kimligiyle (TelegramBot) sayfayi acar.
    ty.gl / app.hb.biz gibi kisa linkler yurt disi IP'lerde bile og:title ve gercek urun URL'sini verir.
    """
    result = {"title": "", "url": "", "trendyol_id": None}

    for ua in SOCIAL_BOT_AGENTS:
        try:
            resp = cffi_requests.get(
                raw_url,
                headers={
                    "User-Agent": ua,
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "tr-TR,tr;q=0.9",
                },
                cookies=TR_COOKIES,
                allow_redirects=True,
                timeout=15,
            )
            final_u = str(resp.url)
            if not resp.text:
                continue

            soup = BeautifulSoup(resp.text, "html.parser")

            # 1) og:url veya canonical URL
            og_url_el = (
                soup.find("meta", property="og:url")
                or soup.find("link", rel="canonical")
            )
            cand_url = ""
            if og_url_el:
                cand_url = og_url_el.get("content") or og_url_el.get("href") or ""
            if not cand_url and not _is_country_redirect(final_u):
                cand_url = final_u

            # 2) Trendyol product ID
            ty_id = None
            for haystack in (cand_url, final_u, resp.text[:40000]):
                if not haystack:
                    continue
                m = re.search(r"-p-(\d{5,})", haystack)
                if m:
                    ty_id = m.group(1)
                    break

            # 3) og:title / twitter:title / <title>
            raw_title = ""
            for attr, val in (("property", "og:title"), ("name", "twitter:title"), ("name", "title")):
                meta = soup.find("meta", attrs={attr: val})
                if meta and meta.get("content"):
                    raw_title = meta["content"].strip()
                    break
            if not raw_title and soup.title and soup.title.string:
                raw_title = soup.title.string.strip()

            cleaned_title = clean_product_title(raw_title)
            if cleaned_title and not is_gibberish_query(cleaned_title):
                result["title"] = cleaned_title
                result["url"] = cand_url or raw_url
                result["trendyol_id"] = ty_id
                return result

            if ty_id and not result["trendyol_id"]:
                result["trendyol_id"] = ty_id
                result["url"] = cand_url or final_u
        except Exception:
            continue

    return result


def resolve_url(session: cffi_requests.Session, url: str) -> str:
    """Kisa linkleri adim adim cozer; ABD IP'si nedeniyle select-country'ye dusmeyi engeller."""
    current = url
    best_url = url

    for _ in range(8):
        try:
            resp = session.get(
                current,
                allow_redirects=False,
                timeout=15,
                headers=TR_HEADERS,
                cookies=TR_COOKIES,
            )
        except Exception:
            break

        loc = resp.headers.get("location") or resp.headers.get("Location")
        if loc:
            next_url = urljoin(current, loc)
            if _is_country_redirect(next_url):
                nested = _extract_nested_url(next_url)
                if nested and not _is_country_redirect(nested):
                    return nested
                break
            best_url = next_url
            current = next_url
            if "trendyol.com" in next_url.lower() and re.search(r"-p-\d+", next_url):
                return next_url
            continue

        if resp.status_code == 200 and resp.text:
            m = re.search(r"https?://(?:www\.)?trendyol\.com/[^\"'\s<>]+-p-\d+[^\"'\s<>]*", resp.text)
            if m:
                return m.group(0)
            m_hb = re.search(r"https?://(?:www\.)?hepsiburada\.com/[^\"'\s<>]+-p[m]?-[a-zA-Z0-9]+", resp.text)
            if m_hb:
                return m_hb.group(0)
        break

    return best_url


def extract_product_info(session: cffi_requests.Session, raw_url: str, fallback_text: str = "") -> dict:
    # 1) Oncelikle Telegram'in yaptigi gibi sosyal onizleme meta verisini cek (ty.gl icin en saglam yol)
    preview = fetch_social_preview_metadata(raw_url)
    preview_title = preview["title"]
    preview_url = preview["url"]
    trendyol_id = preview["trendyol_id"]

    # 2) Gerekirse normal yonlendirme cozumlemesi yap
    final_url = preview_url if (preview_url and not _is_country_redirect(preview_url)) else resolve_url(session, raw_url)
    parsed = urlparse(final_url)
    path = parsed.path.strip("/")
    host = parsed.netloc.lower()

    if not trendyol_id and "trendyol.com" in host:
        m = re.search(r"-p-(\d+)", path)
        if m:
            trendyol_id = m.group(1)

    query = ""

    # Oncelik 1: Sosyal onizlemeden gelen gercek urun basligi (orn: TEFAL Ingenio UnlimitedOne 6X...)
    if preview_title and not is_gibberish_query(preview_title):
        query = preview_title

    # Oncelik 2: Trendyol urun ID'si bulunduysa dogrudan API'den tam adini cek
    if not query and trendyol_id:
        try:
            r = session.get(
                f"https://public.trendyol.com/discovery-web-productgw-service/api/productDetail/{trendyol_id}"
                "?storefrontId=1&culture=tr-TR",
                headers=TR_HEADERS,
                cookies=TR_COOKIES,
                timeout=12,
            )
            if r.status_code == 200:
                res = r.json().get("result", {})
                brand = (res.get("brand") or {}).get("name", "")
                name = res.get("name", "")
                cand = clean_product_title(f"{brand} {name}".strip())
                if cand and not is_gibberish_query(cand):
                    query = cand
        except Exception:
            pass

    # Oncelik 3: URL slug'indan cikar
    if not query:
        if "trendyol.com" in host:
            parts = [pt for pt in path.split("/") if pt and pt.lower() not in ("en", "tr")]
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

        cleaned_slug = re.sub(r"[-_/]+", " ", unquote(slug)).strip()
        slug_cand = " ".join(cleaned_slug.split()[:7])
        if slug_cand and not is_gibberish_query(slug_cand) and host not in ("ty.gl", "app.hb.biz", "amzn.eu"):
            query = slug_cand

    # Oncelik 4: Kullanicinin linkle birlikte attigi paylasim metni
    if not query and fallback_text and not is_gibberish_query(fallback_text):
        query = fallback_text

    if not query:
        query = ""

    tokens = query.split()
    keywords = ", ".join(t.lower() for t in tokens[:4] if len(t) > 2)

    return {
        "final_url": final_url,
        "search_query": query,
        "trendyol_id": trendyol_id,
        "keywords": keywords,
    }


# ---------- HTML Fiyat Ayristiricilar ----------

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

    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
            found_prices.extend(_extract_prices_from_jsonld(data))
        except Exception:
            continue

    for prop in ("product:price:amount", "og:price:amount"):
        meta = soup.find("meta", property=prop) or soup.find("meta", attrs={"name": prop})
        if meta and meta.get("content"):
            p = parse_turkish_price(meta["content"])
            if p:
                found_prices.append(p)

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


# ---------- 1. Katman: Hizli Tarayicilar ----------

def scan_akakce(session: cffi_requests.Session, query: str, ref_price: float | None) -> list[dict]:
    if not query:
        return []
    queries_to_try = [query]
    words = query.split()
    if len(words) > 5:
        short_q = " ".join(words[:5])
        m_piece = re.search(r"\b(\d+\s*parça)\b", query, flags=re.IGNORECASE)
        if m_piece and m_piece.group(1).lower() not in short_q.lower():
            short_q = f"{short_q} {m_piece.group(1)}"
        queries_to_try.append(short_q)

    for q in queries_to_try:
        try:
            url = f"https://www.akakce.com/arama/?q={quote_plus(q)}"
            resp = session.get(url, timeout=15, headers=TR_HEADERS)
            if resp.status_code == 200:
                res = _parse_akakce_html(resp.text, q, ref_price)
                if res:
                    return res
        except Exception:
            pass
    return []


def scan_trendyol_search(session: cffi_requests.Session, query: str, ref_price: float | None) -> list[dict]:
    if not query:
        return []
    queries_to_try = [query]
    words = query.split()
    if len(words) > 5:
        short_q = " ".join(words[:5])
        m_piece = re.search(r"\b(\d+\s*parça)\b", query, flags=re.IGNORECASE)
        if m_piece and m_piece.group(1).lower() not in short_q.lower():
            short_q = f"{short_q} {m_piece.group(1)}"
        queries_to_try.append(short_q)

    for q in queries_to_try:
        offers = []
        try:
            url = (
                "https://public.trendyol.com/discovery-web-searchgw-service/v2/api/infinite-scroll/sr"
                f"?q={quote_plus(q)}&sst=PRICE_BY_ASC&pi=1&storefrontId=1&culture=tr-TR"
            )
            resp = session.get(url, timeout=15, headers=TR_HEADERS, cookies=TR_COOKIES)
            if resp.status_code != 200:
                continue
            for item in resp.json().get("result", {}).get("products", [])[:20]:
                title = f"{item.get('brand', {}).get('name', '')} {item.get('name', '')}".strip()
                price_obj = item.get("price", {})
                price = parse_turkish_price(price_obj.get("discountedPrice") or price_obj.get("sellingPrice"))
                if not price or is_accessory(title, q) or not matches_model_tokens(title, q):
                    continue
                if ref_price and price < ref_price * 0.45:
                    continue
                item_url = item.get("url", "")
                link = f"https://www.trendyol.com{item_url}" if item_url.startswith("/") else item_url
                offers.append({"store": "Trendyol", "title": title, "price": price, "link": link})
            if offers:
                return offers
        except Exception:
            pass
    return []


def scan_trendyol_detail(session: cffi_requests.Session, trendyol_id: str, url: str) -> tuple[list[dict], list[str]]:
    if not trendyol_id:
        return [], []
    offers, coupons = [], []
    try:
        api_url = (
            f"https://public.trendyol.com/discovery-web-productgw-service/api/productDetail/{trendyol_id}"
            "?storefrontId=1&culture=tr-TR"
        )
        resp = session.get(api_url, timeout=15, headers=TR_HEADERS, cookies=TR_COOKIES)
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
    if not url or _is_country_redirect(url):
        return []
    try:
        resp = session.get(url, timeout=15, headers=TR_HEADERS, cookies=TR_COOKIES)
        if resp.status_code == 200 and not _is_country_redirect(str(resp.url)):
            return _parse_direct_page_html(resp.text, url)
    except Exception:
        pass
    return []


# ---------- 2. Katman: Playwright (Gercek Chrome Yedek Motoru) ----------

def scan_with_playwright(prod: dict) -> list[dict]:
    """Hizli tarama engellenirse gercek Chromium acip sayfayi insan gibi okur."""
    offers = []
    if not prod.get("search_query"):
        return []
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

            try:
                ak_url = f"https://www.akakce.com/arama/?q={quote_plus(prod['search_query'])}"
                page.goto(ak_url, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(2500)
                offers.extend(_parse_akakce_html(page.content(), prod["search_query"], ref))
            except Exception:
                pass

            if prod.get("original_url") and not _is_country_redirect(prod["original_url"]):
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

    if prod.get("search_query"):
        all_offers.extend(scan_akakce(session, prod["search_query"], ref))
        all_offers.extend(scan_trendyol_search(session, prod["search_query"], ref))

    if prod.get("trendyol_id"):
        ty_offers, ty_coupons = scan_trendyol_detail(session, prod["trendyol_id"], prod["original_url"])
        all_offers.extend(ty_offers)
        coupons.extend(ty_coupons)
    elif prod.get("original_url") and not _is_country_redirect(prod["original_url"]):
        all_offers.extend(scan_direct_fast(session, prod["original_url"]))

    if not all_offers:
        all_offers.extend(scan_with_playwright(prod))

    all_offers.sort(key=lambda x: x["price"])
    return all_offers, coupons


# ---------- Kupon ve Sicak Firsat Takibi ----------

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


# ---------- Telegram Komutlari ----------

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
                "• /ekle Tefal Ingenio UnlimitedOne 6X 12 Parça — Link olmadan model adıyla takip et\n"
                "• /liste — Takip edilen ürünler\n"
                "• /hedef 1 14500 — Hedef fiyat belirle\n"
                "• /sorgu 1 Philips XC8156 10 — Arama adını düzelt ve yeniden tara\n"
                "• /kupon 1 philips, süpürge, küçük ev aletleri — Kupon kelimelerini ayarla\n"
                "• /sil 1 2 — Bir veya birden fazla ürünü sil"
            )
        elif text.startswith("/liste"):
            if not state["products"]:
                send_tg("Liste boş. Bir ürün linki veya /ekle komutu göndererek başla.")
            else:
                lines = [
                    f"#{p['id']} | {p['search_query'] or '(İsim belirlenemedi)'}\n"
                    f"  Güncel: {fmt_tl(p.get('last_price'))} ({p.get('last_store') or '—'})\n"
                    f"  En Düşük: {fmt_tl(p.get('lowest_price'))} | Hedef: {fmt_tl(p.get('target_price'))}\n"
                    f"  Kupon kelimeleri: {p.get('coupon_keywords') or '—'}"
                    for p in state["products"]
                ]
                send_tg("\n\n".join(lines))
        elif text.startswith("/ekle"):
            parts = text.split(maxsplit=1)
            if len(parts) < 2 or not parts[1].strip():
                send_tg("Kullanım: /ekle Tefal Ingenio UnlimitedOne 6X 12 Parça")
            else:
                q = parts[1].strip()
                pid = state["next_id"]
                state["next_id"] += 1
                kws = ", ".join(t.lower() for t in q.split()[:4] if len(t) > 2)
                state["products"].append({
                    "id": pid,
                    "original_url": f"https://www.akakce.com/arama/?q={quote_plus(q)}",
                    "search_query": q,
                    "trendyol_id": None,
                    "target_price": None,
                    "reference_price": None,
                    "lowest_price": None,
                    "last_price": None,
                    "last_store": None,
                    "last_url": None,
                    "coupon_keywords": kws,
                    "fail_count": 0,
                    "just_added": True,
                })
        elif text.startswith("/hedef"):
            parts = text.split()
            if len(parts) >= 3 and parts[1].isdigit():
                pid, price = int(parts[1]), parse_turkish_price(parts[2])
                for p in state["products"]:
                    if p["id"] == pid and price:
                        p["target_price"] = price
                        send_tg(f"#{pid} hedef fiyatı {fmt_tl(price)} yapıldı.")
                        break
            else:
                send_tg("Kullanım: /hedef 1 14500")
        elif text.startswith("/sorgu"):
            parts = text.split(maxsplit=2)
            if len(parts) == 3 and parts[1].isdigit():
                pid = int(parts[1])
                for p in state["products"]:
                    if p["id"] == pid:
                        new_q = parts[2].strip()
                        p["search_query"] = new_q
                        p["coupon_keywords"] = ", ".join(t.lower() for t in new_q.split()[:4] if len(t) > 2)
                        p["reference_price"] = None
                        p["lowest_price"] = None
                        p["last_price"] = None
                        p["just_added"] = True
                        send_tg(f"#{pid} arama metni '{new_q}' olarak güncellendi, yeni fiyatlar taranıyor...")
                        break
            else:
                send_tg("Kullanım: /sorgu 1 Philips XC8156 10")
        elif text.startswith("/kupon"):
            parts = text.split(maxsplit=2)
            if len(parts) == 3 and parts[1].isdigit():
                pid = int(parts[1])
                for p in state["products"]:
                    if p["id"] == pid:
                        p["coupon_keywords"] = parts[2].strip()
                        send_tg(f"#{pid} kupon kelimeleri güncellendi: {p['coupon_keywords']}")
                        break
            else:
                send_tg("Kullanım: /kupon 1 philips, süpürge, küçük ev aletleri")
        elif text.startswith("/sil"):
            parts = text.split()[1:]
            ids_to_del = {int(x) for x in parts if x.isdigit()}
            if not ids_to_del:
                send_tg("Kullanım: /sil 1 (veya /sil 1 2)")
            else:
                removed = [p["id"] for p in state["products"] if p["id"] in ids_to_del]
                state["products"] = [p for p in state["products"] if p["id"] not in ids_to_del]
                if removed:
                    send_tg(", ".join(f"#{i}" for i in removed) + " takipten çıkarıldı.")
                else:
                    send_tg("Belirtilen numara listede bulunamadı. Kontrol için /liste yaz.")
        else:
            url_match = re.search(r"(https?://\S+)", text)
            if url_match:
                raw_url = url_match.group(1)
                after_url = text[url_match.end():].strip()
                target = None
                if after_url and re.fullmatch(r"[\d.,]+\s*(?:tl|₺)?", after_url, flags=re.IGNORECASE):
                    target = parse_turkish_price(after_url)

                fallback_title = clean_share_text(text, raw_url)
                info = extract_product_info(session, raw_url, fallback_text=fallback_title)
                pid = state["next_id"]
                state["next_id"] += 1
                state["products"].append({
                    "id": pid,
                    "original_url": info["final_url"],
                    "search_query": info["search_query"],
                    "trendyol_id": info["trendyol_id"],
                    "target_price": target,
                    "reference_price": None,
                    "lowest_price": None,
                    "last_price": None,
                    "last_store": None,
                    "last_url": None,
                    "coupon_keywords": info["keywords"],
                    "fail_count": 0,
                    "just_added": True,
                })


# ---------- Ana Tarama Dongusu ----------

def run_scans(session: cffi_requests.Session, state: dict) -> None:
    seen = set(state.get("seen_coupons", []))

    for p in state["products"]:
        offers, coupons = find_best_offers(session, p)

        if not offers:
            p["fail_count"] = p.get("fail_count", 0) + 1
            if p.pop("just_added", False):
                name_hint = p["search_query"] or "(kısa linkten ürün adı okunamadı)"
                send_tg(
                    f"Ürün #{p['id']} eklendi ancak '{name_hint}' için fiyat çekilemedi.\n"
                    f"Model adını yazıp hemen taratmak için: /sorgu {p['id']} Marka Model Adı"
                )
            elif p["fail_count"] == 5:
                send_tg(f"UYARI: #{p['id']} ({p['search_query']}) 5 kez üst üste taranamadı.")
            continue

        p["fail_count"] = 0
        best = offers[0]
        new_price = best["price"]
        old_price = p.get("last_price")
        lowest = p.get("lowest_price")
        target = p.get("target_price")

        if p.get("reference_price") is None:
            p["reference_price"] = new_price

        is_new = p.pop("just_added", False)
        new_lowest = min(lowest, new_price) if lowest is not None else new_price

        p["last_price"] = new_price
        p["last_store"] = best["store"]
        p["last_url"] = best["link"]
        p["lowest_price"] = new_lowest
        p["updated_at"] = datetime.now(timezone.utc).isoformat()

        if is_new:
            top_lines = "\n".join(f"• {o['store']}: {fmt_tl(o['price'])}" for o in offers[:4])
            send_tg(
                f"Takibe alındı (#{p['id']})\n"
                f"Ürün: {p['search_query']}\n"
                f"Hedef fiyat: {fmt_tl(target)}\n"
                f"Kupon kelimeleri: {p['coupon_keywords']}\n\n"
                f"Bulunan en iyi fiyatlar:\n{top_lines}\n\n"
                f"En ucuz link: {best['link']}"
            )
        else:
            reasons = []
            if target and new_price <= target and (old_price is None or new_price < old_price):
                reasons.append("HEDEF FİYAT TUTTU")
            if lowest is not None and new_price < lowest:
                reasons.append("YENİ EN DÜŞÜK FİYAT")
            elif old_price and new_price <= old_price * 0.97:
                drop_pct = ((old_price - new_price) / old_price) * 100
                reasons.append(f"ANLIK DÜŞÜŞ (-%{drop_pct:.1f})")

            if reasons:
                send_tg(
                    f"ALARM: {' | '.join(reasons)}\n"
                    f"Ürün: {p['search_query']} (#{p['id']})\n"
                    f"Yeni Fiyat: {fmt_tl(new_price)} ({best['store']})\n"
                    f"Önceki Fiyat: {fmt_tl(old_price)}\n"
                    f"Link: {best['link']}"
                )

        for c_text in coupons:
            c_hash = hashlib.sha256(f"ty:{p['id']}:{c_text}".encode()).hexdigest()
            if c_hash not in seen:
                seen.add(c_hash)
                state["seen_coupons"].append(c_hash)
                send_tg(
                    f"MAĞAZA KUPONU (#{p['id']} - {p['search_query']})\n"
                    f"{c_text}\nLink: {p['original_url']}"
                )

    check_all_coupon_sources(session, state)


def main() -> None:
    state = load_state()
    with cffi_requests.Session(impersonate="chrome") as session:
        process_telegram_inbox(session, state)
        run_scans(session, state)
    save_state(state)


if __name__ == "__main__":
    main()
