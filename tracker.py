import calendar
import email.utils
import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlparse

import feedparser
from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests

STATE_FILE = Path("state.json")
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
ALLOWED_CHAT_ID = int(os.environ["ALLOWED_CHAT_ID"])
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL_OVERRIDE = os.getenv("GEMINI_MODEL", "").strip()
MAX_COUPON_AGE_HOURS = float(os.getenv("MAX_COUPON_AGE_HOURS", "2"))
MAX_COUPON_AGE_SECONDS = int(MAX_COUPON_AGE_HOURS * 3600)

GEMINI_MODELS = [
    m for m in [GEMINI_MODEL_OVERRIDE, "gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash"]
    if m
]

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

# Aksesuar / yedek parca ayirici ifadeler ('şarjlı', 'torbasız', 'filtreli', 'LED başlık' gibi gercek urunleri ASLA elemez)
ACCESSORY_PHRASES = (
    "uyumlu", "yedek parça", "yedek parca", "yedek filtre", "yedek bez",
    "yedek başlık", "yedek baslik", "yedek batarya", "yedek pil", "yedek fırça",
    "yedek firca", "yedek hortum", "yedek boru", "yedek mop", "yedek ped",
    "filtre seti", "filtre paketi", "filtresi", "hepa filtre", "motor filtresi",
    "şarj aleti", "sarj aleti", "şarj cihazı", "sarj cihazi", "şarj adaptörü",
    "sarj adaptoru", "şarj kablosu", "sarj kablosu", "güç adaptörü", "guc adaptoru",
    "mop bezi", "mop pedi", "mop ped", "paspas bezi", "mikrofiber bez",
    "toz torbası", "toz torbasi", "süpürge torbası", "supurge torbasi",
    "süpürge başlığı", "supurge basligi", "süpürge hortumu", "supurge hortumu",
    "fırça rulosu", "firca rulosu", "rulo fırça", "rulo firca",
    "duvar askısı", "duvar askisi", "askı aparatı", "aski aparati",
    "toz haznesi", "su haznesi", "su tankı", "su tanki", "koruyucu kılıf",
    "koruyucu kilif", "silikon kılıf", "silikon kilif", "için filtre", "icin filtre",
    "için başlık", "icin baslik", "için batarya", "icin batarya", "için adaptör",
    "için bez", "icin bez", "için mop", "icin mop",
)

ACCESSORY_STANDALONE_WORDS = (
    "adaptör", "adaptor", "kılıf", "kilif", "yedek", "aparat", "aparatı", "aparati",
)

UNIT_SUFFIXES = {
    "w", "watt", "kw", "v", "volt", "a", "mah", "ah", "ml", "lt", "l",
    "gr", "g", "kg", "mg", "cm", "mm", "m", "mt", "dk", "sn", "saat",
    "ay", "yil", "yıl", "gb", "tb", "mb", "hz", "khz", "mhz", "ghz",
    "rpm", "devir", "k", "lm", "lumen", "db", "bar", "pa", "aw", "fps",
    "mp", "px", "p", "x", "tl", "adet", "parca", "parça", "li", "lu", "lü", "lı",
}

NUMERIC_STOP_NEXT_WORDS = {
    "serisi", "seri", "series", "w", "watt", "devir", "rpm", "mah", "ml",
    "gr", "kg", "cm", "mm", "dk", "ay", "yıl", "yil", "tl", "lumen",
    "kelvin", "parça", "parca", "adet", "emiş", "emis", "pa", "aw",
}

# Pazarlama / dolgu sozcukleri (arama sorgusuna girmemeli)
MARKETING_NOISE_PATTERNS = [
    r"\b\d+\s*(?:derece|°)\s*(?:dönen|donen|emiş|emis)?\b",
    r"\b\d+\s*(?:dk|dakika|saat)(?:'?ya|'ye|ya|ye)?\s*(?:kadar)?\s*(?:kullanım|kullanim|pil|şarj|sarj)?\b",
    r"\b(?:led|turbo|akıllı|akilli|güçlü|guclu|yüksek|yuksek|ultra|süper|super)\s+(?:başlık|baslik|emiş|emis|performans|motor|ışık|isik)\b",
    r"\b(?:ayakta\s+durabilen|kendi\s+kendine\s+\w+|ıslak\s+kuru\s+temizlik\s+özelliği\s+ile\s+kullanım\s+kolaylığı)\b",
    r"\b(?:kullanım\s+kolaylığı|kullanim\s+kolayligi|yüksek\s+kalite|yuksek\s+kalite|orijinal\s+ürün|orijinal\s+urun|garantili|hediyeli|fırsat|firsat|kampanyalı|kampanyali|özel\s+fiyat|ozel\s+fiyat|indirimli|yeni\s+nesil|profesyonel|ergonomik|sessiz\s+çalışma|yapışmaz|yapismaz|indüksiyon\s+uyumlu|dayanıklı|dayanikli)\b",
]

GENERIC_PRODUCT_WORDS = {
    "büyük", "buyuk", "küçük", "kucuk", "tava", "tencere", "seti", "set",
    "takımı", "takimi", "süpürge", "supurge", "dik", "dikey", "kablosuz",
    "şarjlı", "sarjli", "makinesi", "makine", "robot", "çay", "cay",
    "kahve", "blender", "mixer", "mikser", "ütü", "utu", "çamaşır", "camasir",
    "bulaşık", "bulasik", "buzdolabı", "buzdolabi", "fırın", "firin",
    "serisi", "seri", "yeni", "siyah", "beyaz", "gri", "mavi", "kırmızı",
    "kirmizi", "inox", "çelik", "celik", "parça", "parca", "adet",
}

COUPON_STOPWORDS = {
    "serisi", "seri", "kablosuz", "kadar", "kullanım", "kullanim", "emiş",
    "emis", "özel", "ozel", "indirimli", "fiyata", "satın", "satin", "alın",
    "alin", "ürününü", "urununu", "trendyol", "hepsiburada", "yeni", "büyük",
    "buyuk", "küçük", "kucuk", "başlık", "baslik", "led", "aqua", "plus",
    "derece", "dönen", "donen", "ayakta", "durabilen", "temizlik", "özelliği",
    "ozelligi", "kolaylığı", "kolayligi", "kendi", "kendine", "şarjlı", "sarjli",
    "ıslak", "islak", "kuru", "siyah", "beyaz", "gri", "mavi",
}

GENERAL_COUPON_TRIGGERS = (
    "tık hızı", "tik hizi", "tüm ürünlerde", "tum urunlerde",
    "alt limitsiz", "sepette net", "kupon kodu", "süper kupon",
    "super kupon", "n11 kupon", "hepsiburada kupon", "trendyol kupon",
    "amazon kupon", "küçük ev alet", "kucuk ev alet",
)


# ---------- Durum ve Yardimcilar ----------

def load_state() -> dict:
    if STATE_FILE.exists():
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        data.setdefault("last_update_id", 0)
        data.setdefault("next_id", 1)
        data.setdefault("products", [])
        data.setdefault("seen_coupons", [])
        data.setdefault("ai_offer_cache", {})
        for p in data["products"]:
            p.setdefault("uid", uuid.uuid4().hex[:12])
            p.setdefault("extra_urls", [])
            p.setdefault("search_queries", [])
        return data
    return {
        "last_update_id": 0,
        "next_id": 1,
        "products": [],
        "seen_coupons": [],
        "ai_offer_cache": {},
    }


def save_state(state: dict) -> None:
    state["seen_coupons"] = state.get("seen_coupons", [])[-600:]
    cache = state.get("ai_offer_cache", {})
    if len(cache) > 400:
        keys_to_keep = list(cache.keys())[-400:]
        state["ai_offer_cache"] = {k: cache[k] for k in keys_to_keep}
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def reindex_products(state: dict) -> list[tuple[int, int, str]]:
    """Bosluklari kapatir ve urunleri 1, 2, 3... diye siralar."""
    changes = []
    for new_id, prod in enumerate(state.get("products", []), start=1):
        old_id = prod.get("id")
        if old_id != new_id:
            if old_id is not None:
                name = prod.get("canonical_name") or prod.get("search_query") or f"Ürün #{old_id}"
                changes.append((old_id, new_id, name))
            prod["id"] = new_id
    state["next_id"] = len(state.get("products", [])) + 1
    return changes


def normalize_url_for_compare(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url.strip())
    host = parsed.netloc.lower().replace("www.", "")
    path = parsed.path.rstrip("/").lower()
    if not host:
        return ""
    if host == "akakce.com" and path == "/arama":
        return ""
    return f"{host}{path}"


def is_product_page_url(url: str) -> bool:
    if not url or _is_country_redirect(url):
        return False
    parsed = urlparse(url)
    host = parsed.netloc.lower().replace("www.", "")
    path = parsed.path.rstrip("/").lower()
    if host == "akakce.com" and path == "/arama":
        return False
    return bool(host)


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
    """
    Sadece gercek aksesuar/yedek parca ilanlarini eler (kelime siniri kontroluyle).
    'Şarjlı', 'Toz Torbasız', 'HEPA Filtreli', 'LED Başlık', 'Standlı' gibi asil urun ozelliklerini ASLA elemez.
    """
    t_low, q_low = title.lower(), query.lower()

    for phrase in ACCESSORY_PHRASES:
        if phrase not in q_low and re.search(rf"(?<![a-zğüşöçı]){re.escape(phrase)}(?![a-zğüşöçı])", t_low):
            return True

    for word in ACCESSORY_STANDALONE_WORDS:
        if word not in q_low and re.search(rf"(?<![a-zğüşöçı]){re.escape(word)}(?![a-zğüşöçı])", t_low):
            return True

    return False


def extract_model_codes(text: str) -> list[str]:
    if not text:
        return []

    found = []
    seen = set()

    patterns = [
        r"(?<![A-Za-z0-9])([A-Za-z]{1,4}\d{3,6}(?:[/-][A-Za-z0-9]{1,4})?)(?![A-Za-z0-9])",
        r"(?<![A-Za-z0-9])([A-Za-z]{2,4}-[A-Za-z0-9]*\d{2,}[A-Za-z0-9]*)(?![A-Za-z0-9])",
        r"(?<![A-Za-z0-9])(\d{3,5}[A-Za-z]{1,3}(?:[/-][A-Za-z0-9]{1,4})?)(?![A-Za-z0-9])",
        r"(?<![A-Za-z0-9])(\d{4,6}/\d{1,3})(?![A-Za-z0-9])",
    ]
    for pat in patterns:
        for m in re.finditer(pat, text):
            code = m.group(1)
            low = code.lower()
            m_unit = re.fullmatch(r"\d+([a-zA-ZğüşöçıİĞÜŞÖÇ]+)", code)
            if m_unit and m_unit.group(1).lower() in UNIT_SUFFIXES:
                continue
            if re.fullmatch(r"20[12]\d[a-z]?", low):
                continue
            if low not in seen:
                seen.add(low)
                found.append(code)

    if not found:
        tokens = re.findall(r"[A-Za-z0-9ğüşöçıİĞÜŞÖÇ/.-]+", text)
        for idx, tok in enumerate(tokens):
            if re.fullmatch(r"\d{4,6}", tok):
                if tok.endswith("000") and len(tok) == 4:
                    continue
                next_w = tokens[idx + 1].lower() if idx + 1 < len(tokens) else ""
                if next_w in NUMERIC_STOP_NEXT_WORDS:
                    continue
                if tok not in seen:
                    seen.add(tok)
                    found.append(tok)

    return found


def extract_spec_tags(text: str) -> set[str]:
    """Ayirt edici set/kapasite etiketlerini cikarir (orn: '12 parca', '256 gb', '6x', '11 kg')."""
    tags = set()
    if not text:
        return tags
    low = text.lower().replace("parça", "parca")
    for m in re.finditer(r"\b(\d+)\s*(parca|gb|tb|kg|lt|ml|cm|mm|w)\b", low):
        tags.add(f"{m.group(1)}{m.group(2)}")
    for m in re.finditer(r"\b(\d+x)\b", low):
        tags.add(m.group(1))
    return tags


def extract_core_series_tokens(text: str) -> set[str]:
    """Marka ve seri adini temsil eden ayirt edici kelimeleri cikarir (jenerik kategori kelimelerini atar)."""
    if not text:
        return set()
    cleaned = strip_marketing_fluff(text).lower()
    raw_tokens = re.findall(r"[a-z0-9ğüşöçı]+", cleaned)
    return {t for t in raw_tokens if len(t) >= 2 and t not in GENERIC_PRODUCT_WORDS and not t.isdigit()}


def _canonical_model_signature(code: str) -> tuple[str, str]:
    parts = re.split(r"[/-]", code.lower())
    base = re.sub(r"[^a-z0-9]", "", parts[0])
    suffix = re.sub(r"[^a-z0-9]", "", parts[1]) if len(parts) > 1 else ""
    return base, suffix


def _numeric_core(code_base: str) -> str:
    m = re.search(r"(\d{4,6})", code_base)
    return m.group(1) if m else ""


def extract_brand_word(text: str) -> str:
    words = [w.lower() for w in re.findall(r"[a-zA-ZğüşöçıİĞÜŞÖÇ]+", text or "") if len(w) >= 3]
    return words[0] if words else ""


def matches_brand(title: str, query: str) -> bool:
    brand = extract_brand_word(query)
    if not brand:
        return True
    return brand in title.lower()


def matches_model_tokens(title: str, query: str) -> bool:
    title_low = title.lower()
    compact = re.sub(r"[^a-z0-9]", "", title_low)

    if not matches_brand(title, query):
        return False

    model_codes = extract_model_codes(query)
    if model_codes:
        for code in model_codes:
            base, suffix = _canonical_model_signature(code)
            num_core = _numeric_core(base)

            matched_base = False
            if base and base in compact:
                matched_base = True
            elif num_core and re.search(rf"(?<!\d){re.escape(num_core)}(?!\d)", title_low):
                m_pref = re.search(rf"([a-z]{{1,4}}){re.escape(num_core)}", title_low)
                q_pref = re.match(r"([a-z]+)", base)
                if m_pref and q_pref and m_pref.group(1) != q_pref.group(1):
                    return False
                matched_base = True

            if not matched_base:
                return False

            if suffix:
                anchor = base if (base and base in title_low) else (num_core or base)
                if anchor:
                    m_var = re.search(rf"{re.escape(anchor)}[/\-\s]?(\d{{1,3}})\b", title_low)
                    if m_var and m_var.group(1) != suffix:
                        return False
        return True

    num_tokens = [t.lower() for t in re.findall(r"[a-zA-Z]*\d{3,}[a-zA-Z]*", query)]
    if num_tokens and not all(tok in compact for tok in num_tokens):
        return False

    return True


def is_gibberish_query(text: str) -> bool:
    s = text.strip().lower()
    if not s or s in BAD_SLUGS:
        return True
    if any(bad in s for bad in BAD_TITLE_PHRASES):
        return True
    tokens = s.split()
    if not tokens:
        return True
    alnum_mixed = [t for t in tokens if re.search(r"[a-z]", t) and re.search(r"\d", t)]
    if len(alnum_mixed) == len(tokens):
        return True
    return False


def strip_marketing_fluff(text: str) -> str:
    s = text or ""
    for pat in MARKETING_NOISE_PATTERNS:
        s = re.sub(pat, " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def clean_product_title(raw_title: str) -> str:
    if not raw_title:
        return ""
    s = raw_title.strip()
    if any(bad in s.lower() for bad in BAD_TITLE_PHRASES):
        return ""

    suffix_patterns = [
        r"\s*[-|•]\s*Fiyat[ıi].*$",
        r"\s*[-|•]\s*Trendyol.*$",
        r"\s*[-|•]\s*Hepsiburada.*$",
        r"\s*[-|•]\s*n11\.?com?.*$",
        r"\s*[:|\-]\s*Amazon\.com\.tr.*$",
        r"\s*[-|•]\s*Akakçe.*$",
        r"\s*ürününü\s+Trendyol['’]?a\s+özel.*$",
        r"Trendyol['’]?a\s+özel.*$",
        r"En\s+Ucuz\s+Fiyatları.*$",
    ]
    for pat in suffix_patterns:
        s = re.sub(pat, "", s, flags=re.IGNORECASE)

    s = re.sub(r"[,;|•]+", " ", s)
    s = re.sub(r"[^\w\s/\-ğüşöçıİĞÜŞÖÇ+]", " ", s)
    s = re.sub(r"\s+-\s+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _preserve_spec_when_truncating(text: str, max_words: int) -> str:
    """Metni kisaltirken sondaki '12 Parça', '256 GB' gibi kritik set/kapasite bilgisini korur."""
    words = text.split()
    if len(words) <= max_words:
        return text
    m_spec = re.search(r"\b(\d+\s*(?:parça|parca|gb|tb|lt|kg|cm))\b", text, flags=re.IGNORECASE)
    short = " ".join(words[:max_words])
    if m_spec and m_spec.group(1).lower() not in short.lower():
        # Spec'i sigdirmak icin sondan gereksiz jenerik kelimeleri at
        base_words = words[: max(2, max_words - 2)]
        short = f"{' '.join(base_words)} {m_spec.group(1)}"
    return re.sub(r"\s+", " ", short).strip()


def generate_compact_search_queries(primary_query: str, extra_queries: list[str] | None = None, brand_hint: str = "") -> list[str]:
    """
    Bir urun icin kisa, pazarlama kelimesiz, set/kapasite bilgisini koruyan arama listesi uretir.
    Orn: 'Philips XC8156/10' -> ['Philips XC8156/10', 'Philips XC8156', 'Philips 8156/10', 'Philips 8156']
    Orn: 'TEFAL Ingenio UnlimitedOne 6X Büyük Tava Tencere Seti 12 Parça' -> ['TEFAL Ingenio UnlimitedOne 6X 12 Parça', ...]
    """
    variants = []

    def add(v: str):
        v = strip_marketing_fluff(v)
        v = re.sub(r"[,;|•]+", " ", v)
        v = re.sub(r"\s+", " ", v).strip()
        if not v or is_gibberish_query(v):
            return
        words = v.split()
        if len(words) > 6:
            codes = extract_model_codes(v)
            b = brand_hint or extract_brand_word(v)
            if codes and b:
                v = f"{b} {codes[0]}"
            else:
                v = _preserve_spec_when_truncating(v, 6)
        low_existing = {x.lower() for x in variants}
        if v.lower() not in low_existing:
            variants.append(v)

    add(primary_query)
    for q in (extra_queries or []):
        add(q)

    seed_text = " ".join([primary_query] + list(extra_queries or []))
    codes = extract_model_codes(seed_text)
    brand = brand_hint.strip() if brand_hint else ""
    if not brand:
        bw = [w for w in primary_query.split() if re.search(r"[A-Za-zğüşöçıİĞÜŞÖÇ]{2,}", w)]
        brand = bw[0] if bw else ""

    if codes and brand:
        code = codes[0]
        base, suffix = _canonical_model_signature(code)
        num_core = _numeric_core(base)
        add(f"{brand} {code}")
        if "/" in code:
            add(f"{brand} {code.split('/')[0]}")
        elif "-" in code and suffix:
            add(f"{brand} {code.split('-')[0]}")
        if num_core and num_core != base:
            if suffix:
                add(f"{brand} {num_core}/{suffix}")
            add(f"{brand} {num_core}")
        if "/" in code:
            add(f"{brand} {code.replace('/', ' ')}")
    else:
        stripped = strip_marketing_fluff(primary_query)
        short_spec = _preserve_spec_when_truncating(stripped, 6)
        add(short_spec)
        words = stripped.split()
        if len(words) > 4:
            add(_preserve_spec_when_truncating(stripped, 5))

    return variants[:5]


def build_smart_query(title: str, extra_text: str = "") -> tuple[str, str, list[str]]:
    cleaned_title = clean_product_title(title)
    cleaned_extra = clean_product_title(extra_text)
    combined = f"{cleaned_title} {cleaned_extra}".strip()

    if not combined:
        return "", "", []

    brand_words = [w for w in cleaned_title.split() if re.search(r"[A-Za-zğüşöçıİĞÜŞÖÇ]{2,}", w)]
    if not brand_words:
        brand_words = [w for w in cleaned_extra.split() if re.search(r"[A-Za-zğüşöçıİĞÜŞÖÇ]{2,}", w)]
    brand = brand_words[0] if brand_words else ""

    model_codes = extract_model_codes(cleaned_title) or extract_model_codes(cleaned_extra)

    if model_codes and brand:
        primary_code = model_codes[0]
        query = f"{brand} {primary_code}" if primary_code.lower() != brand.lower() else primary_code
    else:
        stripped = strip_marketing_fluff(cleaned_title or cleaned_extra)
        query = _preserve_spec_when_truncating(stripped, 6)

    search_queries = generate_compact_search_queries(query, brand_hint=brand)

    kw_list = []
    if brand:
        kw_list.append(brand.lower())
    if model_codes:
        base_code = re.split(r"[/-]", model_codes[0])[0].lower()
        if base_code and base_code not in kw_list:
            kw_list.append(base_code)
        num_core = _numeric_core(base_code)
        if num_core and num_core not in kw_list:
            kw_list.append(num_core)
    for tok in (cleaned_title or cleaned_extra).split():
        t_low = tok.lower()
        if (
            len(t_low) >= 4
            and t_low not in COUPON_STOPWORDS
            and t_low not in kw_list
            and re.fullmatch(r"[a-zğüşöçı]+", t_low)
        ):
            kw_list.append(t_low)
        if len(kw_list) >= 5:
            break

    return query.strip(), ", ".join(kw_list), search_queries


def clean_share_text(text: str, raw_url: str) -> str:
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


# ---------- Zaman / Tazelik Kontrolu (En Fazla 2 Saatlik Kuponlar) ----------

def parse_iso_utc(dt_str: str) -> datetime | None:
    if not dt_str:
        return None
    try:
        s = dt_str.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def parse_feed_entry_utc(entry) -> datetime | None:
    for attr in ("published_parsed", "updated_parsed", "created_parsed"):
        ts = entry.get(attr)
        if ts:
            try:
                return datetime.fromtimestamp(calendar.timegm(ts), tz=timezone.utc)
            except Exception:
                pass
    for attr in ("published", "updated", "created"):
        raw = entry.get(attr)
        if raw:
            try:
                dt = email.utils.parsedate_to_datetime(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(timezone.utc)
            except Exception:
                dt = parse_iso_utc(raw)
                if dt:
                    return dt
    return None


def is_fresh_coupon(published_utc: datetime | None, now_utc: datetime | None = None) -> tuple[bool, str]:
    """
    Sadece en fazla MAX_COUPON_AGE_SECONDS (varsayilan 2 saat) eski paylasimlari kabul eder.
    Tarihi okunamayan eski/belirsiz paylasimlari reddeder.
    """
    if published_utc is None:
        return False, ""
    now = now_utc or datetime.now(timezone.utc)
    age_sec = (now - published_utc).total_seconds()
    # Saat kaymasi icin -5 dk tolerans, ust sinir kesin MAX_COUPON_AGE_SECONDS (2 saat)
    if age_sec < -300 or age_sec > MAX_COUPON_AGE_SECONDS:
        return False, ""
    mins = max(1, int(age_sec // 60))
    if mins < 60:
        return True, f"{mins} dk önce"
    hours = mins // 60
    rem = mins % 60
    return True, (f"{hours} sa {rem} dk önce" if rem else f"{hours} sa önce")


# ---------- Yapay Zeka Katmani (Google Gemini Ucretsiz API) ----------

def _extract_json_object(raw_text: str) -> dict | None:
    if not raw_text:
        return None
    s = raw_text.strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except Exception:
        m = re.search(r"\{.*\}", s, flags=re.DOTALL)
        if m:
            try:
                obj = json.loads(m.group(0))
                return obj if isinstance(obj, dict) else None
            except Exception:
                return None
    return None


def call_gemini_json(prompt: str, temperature: float = 0.1) -> dict | None:
    if not GEMINI_API_KEY:
        return None

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": temperature,
            "responseMimeType": "application/json",
        },
    }

    for model in GEMINI_MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
        try:
            resp = cffi_requests.post(url, json=payload, timeout=25)
            if resp.status_code != 200:
                continue
            data = resp.json()
            candidates = data.get("candidates") or []
            if not candidates:
                continue
            parts = (candidates[0].get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts)
            parsed = _extract_json_object(text)
            if parsed is not None:
                return parsed
        except Exception:
            continue

    return None


def ai_parse_product(title: str, description: str, url: str, user_text: str) -> dict | None:
    if not GEMINI_API_KEY:
        return None
    if not any((title, description, user_text)):
        return None

    prompt = (
        "Sen bir Türkiye e-ticaret fiyat arama uzmanısın. Aşağıdaki ham ürün başlığı/açıklamasındaki "
        "TÜM uzun pazarlama ve özellik cümlelerini (örn. '360 derece dönen başlık', 'LED başlık', "
        "'ayakta durabilen', '80 dk kullanım', 'ıslak kuru temizlik özelliği', 'yüksek emiş gücü' vb.) "
        "TAMAMEN AT ve sadece e-ticaret arama kutusunda en doğru sonuçları getirecek KISA ürün kimliğini çıkar.\n\n"
        f"URL: {url}\n"
        f"Başlık: {title}\n"
        f"Açıklama: {description}\n"
        f"Kullanıcı mesajı: {user_text}\n\n"
        "KESİN KURALLAR:\n"
        "1. search_query: EN KISA VE NET ana arama metni olsun (en fazla 2-5 kelime, SIFIR pazarlama sıfatı!). "
        "Örnek: 'Philips XC8156/10', 'Arçelik 11142', 'Homend 1711H', 'Tefal Ingenio UnlimitedOne 6X 12 Parça'.\n"
        "2. search_queries: Akakçe ve Trendyol'da farklı satıcıların yazdığı kısaltmaları yakalamak için 3-4 adet KISA arama sorgusu listesi üret. "
        "Örnek: Philips XC8156/10 için ['Philips XC8156/10', 'Philips XC8156', 'Philips 8156/10', 'Philips 8156']. "
        "Hiçbirinde uzun açıklama cümlesi olmasın!\n"
        "3. canonical_name: Kullanıcının Telegram'da göreceği temiz, kısa ama net ürün adı (en fazla 8 kelime, örn. 'Philips 8000 Serisi Aqua Plus XC8156/10 Dikey Süpürge').\n"
        "4. must_have: Eşleşen ilanda mutlaka bulunması gereken 1-3 kritik belirteç (örn. ['Philips', '8156', '10']).\n"
        "5. avoid: Karışabilecek yanlış modeller, farklı parça sayıları veya aksesuarlar (maks 4 öğe).\n"
        "6. coupon_keywords: Kupon taraması için 4-6 adet küçük harfli Türkçe kelime (marka, model kodu, sayısal kod, kategori; virgülle ayrılmış).\n"
        "7. confidence: 'high', 'medium' veya 'low'.\n"
        "8. note: 1 kısa Türkçe doğrulama cümlesi.\n\n"
        'Sadece geçerli JSON döndür: {"canonical_name": "", "search_query": "", "search_queries": [], '
        '"must_have": [], "avoid": [], "coupon_keywords": "", "confidence": "high", "note": ""}'
    )
    res = call_gemini_json(prompt, temperature=0.0)
    if not res or not res.get("search_query"):
        return None

    raw_sq = str(res.get("search_query", "")).strip()
    raw_list = [str(x).strip() for x in (res.get("search_queries") or []) if str(x).strip()]
    brand_hint = extract_brand_word(raw_sq or str(res.get("canonical_name", "")))
    compact_list = generate_compact_search_queries(raw_sq, raw_list, brand_hint=brand_hint)
    if not compact_list:
        return None

    res["search_query"] = compact_list[0]
    res["search_queries"] = compact_list
    return res


def optimize_existing_products(state: dict) -> list[str]:
    updates = []
    for p in state.get("products", []):
        if p.get("queries_optimized") and p.get("search_queries"):
            continue
        cur_q = (p.get("search_query") or "").strip()
        cur_cname = (p.get("canonical_name") or "").strip()
        if not cur_q and not cur_cname:
            continue

        ai_info = ai_parse_product(cur_cname or cur_q, cur_q, p.get("original_url", ""), "")
        if ai_info:
            new_q = ai_info["search_query"]
            new_list = ai_info["search_queries"]
            if ai_info.get("canonical_name"):
                p["canonical_name"] = ai_info["canonical_name"]
            if ai_info.get("must_have"):
                p["must_have"] = ai_info["must_have"]
            if ai_info.get("avoid"):
                p["avoid"] = ai_info["avoid"]
        else:
            new_q, _, new_list = build_smart_query(cur_cname or cur_q, cur_q)

        if new_q:
            old_q = cur_q
            p["search_query"] = new_q
            p["search_queries"] = new_list or generate_compact_search_queries(new_q)
            p["queries_optimized"] = True
            if old_q.lower() != new_q.lower():
                updates.append(
                    f"• #{p['id']} sorgusu sadeleştirildi:\n"
                    f"  Yeni: {' | '.join(p['search_queries'][:4])}"
                )
        else:
            p["queries_optimized"] = True

    return updates


# ---------- Ciftleme Algilama ve Otomatik Birlestirme ----------

def _all_urls_of_product(p: dict) -> set[str]:
    urls = [p.get("original_url", ""), p.get("last_url", ""), p.get("trendyol_url", "")]
    urls.extend(p.get("extra_urls") or [])
    return {normalize_url_for_compare(u) for u in urls if normalize_url_for_compare(u)}


def products_match_by_rules(info_a: dict, prod_b: dict) -> bool:
    """
    Iki urunun birebir ayni urun olup olmadigini kural tabanli kontrol eder.
    Hem yeni urun eklerken hem de state.json icindeki mevcut ciftleri temizlerken kullanilir.
    """
    # 1) Ortak URL (original_url, extra_urls veya ayni urun sayfasi last_url)
    urls_a = {normalize_url_for_compare(u) for u in [
        info_a.get("final_url", ""),
        info_a.get("original_url", ""),
        info_a.get("last_url", ""),
        *list(info_a.get("extra_urls") or []),
    ] if normalize_url_for_compare(u)}
    urls_b = _all_urls_of_product(prod_b)
    if urls_a and urls_b and (urls_a & urls_b):
        return True

    # 2) Ayni Trendyol urun ID'si
    ty_a = info_a.get("trendyol_id")
    ty_b = prod_b.get("trendyol_id")
    if ty_a and ty_b and str(ty_a) == str(ty_b):
        return True

    q_a = (info_a.get("search_query") or "").strip()
    q_b = (prod_b.get("search_query") or "").strip()
    cn_a = (info_a.get("canonical_name") or "").strip()
    cn_b = (prod_b.get("canonical_name") or "").strip()
    full_a = f"{q_a} {cn_a}".strip()
    full_b = f"{q_b} {cn_b}".strip()

    # 3) Ayni sadeleştirilmiş arama sorgusu
    comp_a = re.sub(r"[^a-z0-9ğüşöçı]", "", q_a.lower())
    comp_b = re.sub(r"[^a-z0-9ğüşöçı]", "", q_b.lower())
    if comp_a and comp_b and len(comp_a) >= 6 and comp_a == comp_b:
        return True

    brand_a = extract_brand_word(q_a or cn_a)
    brand_b = extract_brand_word(q_b or cn_b)
    if not brand_a or not brand_b or brand_a != brand_b:
        return False

    # 4) Ayni marka + ayni model kodu (orn: Philips XC8156/10 == Philips 8156/10)
    codes_a = [_canonical_model_signature(c) for c in extract_model_codes(full_a)]
    codes_b = [_canonical_model_signature(c) for c in extract_model_codes(full_b)]
    if codes_a and codes_b:
        for na, sa in codes_a:
            na_num = _numeric_core(na)
            for nb, sb in codes_b:
                nb_num = _numeric_core(nb)
                same_base = (na and na == nb) or (na_num and na_num == nb_num)
                if same_base:
                    if sa and sb and sa != sb:
                        return False
                    return True
        # Ikisinde de farkli model kodu varsa kesin farkli urundur (orn. XC8156 vs XC8057)
        return False

    # 5) Model kodu olmayan urunler (orn: Tefal Ingenio UnlimitedOne 6X 12 Parca):
    # Ayni marka + catismayan set/kapasite etiketleri + yuksek cekirdek seri kelime ortusmesi
    specs_a = extract_spec_tags(full_a)
    specs_b = extract_spec_tags(full_b)
    # Farkli parca sayisi / GB / kg varsa asla birlestirme (orn. 6 Parca vs 12 Parca)
    for unit in ("parca", "gb", "tb", "kg", "lt", "cm"):
        ua = {s for s in specs_a if s.endswith(unit)}
        ub = {s for s in specs_b if s.endswith(unit)}
        if ua and ub and ua != ub:
            return False

    toks_a = extract_core_series_tokens(full_a)
    toks_b = extract_core_series_tokens(full_b)
    if toks_a and toks_b:
        common = toks_a & toks_b
        smaller = min(len(toks_a), len(toks_b))
        # En az 2 ortak seri kelimesi (marka + seri, orn. tefal + ingenio + unlimitedone) ve %75+ kapsama
        if len(common) >= 2 and (len(common) / smaller) >= 0.75:
            # Eger ikisinde de parca/kapasite varsa tutuyor olmali (yukarida kontrol edildi)
            return True

    return False


def ai_find_duplicate_product(new_info: dict, existing_products: list[dict]) -> int | None:
    if not GEMINI_API_KEY or not existing_products:
        return None

    existing_payload = [
        {
            "id": p["id"],
            "canonical_name": p.get("canonical_name") or p.get("search_query"),
            "search_query": p.get("search_query"),
            "must_have": p.get("must_have") or [],
        }
        for p in existing_products
    ]
    new_payload = {
        "canonical_name": new_info.get("canonical_name") or new_info.get("search_query"),
        "search_query": new_info.get("search_query"),
        "must_have": new_info.get("must_have") or [],
        "url": (new_info.get("final_url") or new_info.get("original_url") or "")[:120],
    }

    prompt = (
        "Kullanıcı takip listesine yeni bir ürün gönderdi. Bu ürünün listedeki mevcut ürünlerden "
        "biriyle BİREBİR AYNI ürün olup olmadığını kontrol et.\n\n"
        f"YENİ ÜRÜN: {json.dumps(new_payload, ensure_ascii=False)}\n"
        f"MEVCUT LİSTE: {json.dumps(existing_payload, ensure_ascii=False)}\n\n"
        "Kurallar:\n"
        "- Sadece aynı marka, aynı model kodu ve aynı parça/kapasite ise match_id olarak o ürünün id'sini döndür.\n"
        "- Farklı alt/üst model (örn. XC8156/10 ile XC8057/01) veya farklı parça/GB sayısıysa match_id mutlaka null olsun.\n"
        'Sadece JSON döndür: {"match_id": null, "reason": "kısa gerekçe"}'
    )
    res = call_gemini_json(prompt, temperature=0.0)
    if not res:
        return None
    mid = res.get("match_id")
    if isinstance(mid, int) and any(p["id"] == mid for p in existing_products):
        return mid
    return None


def find_duplicate_product(state: dict, info: dict) -> dict | None:
    products = state.get("products", [])
    if not products:
        return None

    for p in products:
        if products_match_by_rules(info, p):
            return p

    ai_match_id = ai_find_duplicate_product(info, products)
    if ai_match_id is not None:
        for p in products:
            if p["id"] == ai_match_id:
                return p

    return None


def merge_into_existing_product(existing: dict, info: dict, target_price: float | None, mark_merged: bool = True) -> list[str]:
    notes = []

    urls_to_add = [info.get("final_url", ""), info.get("original_url", "")]
    urls_to_add.extend(info.get("extra_urls") or [])
    existing_urls = [existing.get("original_url", "")] + list(existing.get("extra_urls") or [])
    existing_norms = {normalize_url_for_compare(u) for u in existing_urls if u}

    for new_url in urls_to_add:
        new_url_norm = normalize_url_for_compare(new_url)
        if new_url and is_product_page_url(new_url) and new_url_norm and new_url_norm not in existing_norms:
            if not is_product_page_url(existing.get("original_url", "")):
                existing["original_url"] = new_url
            else:
                existing.setdefault("extra_urls", []).append(new_url)
            existing_norms.add(new_url_norm)
            if "yeni mağaza linki eklendi" not in notes:
                notes.append("yeni mağaza linki eklendi")

    if info.get("trendyol_id"):
        if not existing.get("trendyol_id"):
            existing["trendyol_id"] = info["trendyol_id"]
            ty_cand = info.get("trendyol_url") or info.get("final_url") or info.get("original_url") or ""
            if ty_cand and "trendyol.com" in ty_cand.lower():
                existing["trendyol_url"] = ty_cand
            notes.append("Trendyol kupon takibi bağlandı")

    if target_price is not None:
        existing["target_price"] = target_price
        notes.append(f"hedef fiyat {fmt_tl(target_price)} yapıldı")

    # Fiyat gecmisini kaybetme (daha dusuk bilinen fiyati koru)
    if info.get("lowest_price") is not None:
        cur_low = existing.get("lowest_price")
        existing["lowest_price"] = min(cur_low, info["lowest_price"]) if cur_low is not None else info["lowest_price"]
    if existing.get("last_price") is None and info.get("last_price") is not None:
        existing["last_price"] = info["last_price"]
        existing["last_store"] = info.get("last_store")
        existing["last_url"] = info.get("last_url")

    merged_sq = generate_compact_search_queries(
        existing.get("search_query") or info.get("search_query", ""),
        list(existing.get("search_queries") or []) + list(info.get("search_queries") or []),
    )
    if merged_sq:
        existing["search_query"] = merged_sq[0]
        existing["search_queries"] = merged_sq
        existing["queries_optimized"] = True

    old_kws = [k.strip().lower() for k in (existing.get("coupon_keywords") or "").split(",") if k.strip()]
    new_kws = [k.strip().lower() for k in (info.get("keywords") or info.get("coupon_keywords") or "").split(",") if k.strip()]
    merged_kws = list(dict.fromkeys(old_kws + new_kws))[:8]
    if merged_kws:
        existing["coupon_keywords"] = ", ".join(merged_kws)

    if not existing.get("must_have") and info.get("must_have"):
        existing["must_have"] = info["must_have"]
    if not existing.get("avoid") and info.get("avoid"):
        existing["avoid"] = info["avoid"]

    # Daha temiz/kisa ama anlamli canonical_name varsa koru
    new_cname = info.get("canonical_name") or ""
    old_cname = existing.get("canonical_name") or ""
    if not old_cname and new_cname:
        existing["canonical_name"] = new_cname

    if mark_merged:
        existing["just_merged"] = True
        existing["merge_notes"] = notes or ["mevcut kayıt korundu, güncel fiyatlar kontrol edildi"]
    return notes or ["mevcut kayıt korundu"]


def deduplicate_existing_products(state: dict) -> list[str]:
    """
    state.json icinde onceden birikmis cift urunleri (orn. #2+#3 Philips veya #1+#4 Tefal)
    otomatik olarak tek kayitta birlestirir.
    """
    products = state.get("products", [])
    if len(products) < 2:
        return []

    kept = []
    merge_reports = []

    for prod in products:
        matched_target = None
        for kp in kept:
            if products_match_by_rules(prod, kp):
                matched_target = kp
                break

        if matched_target is None and GEMINI_API_KEY and kept:
            mid = ai_find_duplicate_product(prod, kept)
            if mid is not None:
                for kp in kept:
                    if kp["id"] == mid:
                        matched_target = kp
                        break

        if matched_target is not None:
            merge_into_existing_product(
                matched_target,
                prod,
                prod.get("target_price") if matched_target.get("target_price") is None else None,
                mark_merged=False,
            )
            name = matched_target.get("canonical_name") or matched_target.get("search_query")
            merge_reports.append(f"• #{prod['id']} → #{matched_target['id']} ile birleştirildi ({name[:48]})")
        else:
            kept.append(prod)

    if len(kept) != len(products):
        state["products"] = kept

    return merge_reports


# ---------- AI Ilan Dogrulama (Aksesuar Korumali Havuz) ----------

def _offer_cache_key(prod: dict, offer: dict) -> str:
    sig = f"{prod.get('canonical_name') or prod.get('search_query')}|{prod.get('must_have')}|{offer['store']}|{offer['title']}"
    return hashlib.sha256(sig.lower().encode()).hexdigest()[:24]


def _select_ai_candidate_pool(prod: dict, candidates: list[dict], primary_q: str) -> list[dict]:
    """
    ONEMLI: Aksesuar/yedek parca ilanlari ucuz oldugu icin fiyata gore siralamada en uste cikip
    gercek urunleri AI havuzunun disina itmesin diye:
    1) Aksesuar ilanlarini bastan eler.
    2) Model kodunu tutturan ilanlara oncelik verir (ilk 12 slot).
    3) Kalan slotlara (en fazla 4) olasi alternatif ihtimalleri ekler.
    """
    non_acc = [o for o in candidates if not is_accessory(o["title"], primary_q)]
    if not non_acc:
        return candidates[:8]

    strong = []
    other = []
    for o in non_acc:
        if matches_model_tokens(o["title"], primary_q):
            strong.append(o)
        else:
            other.append(o)

    strong.sort(key=lambda x: x["price"])
    other.sort(key=lambda x: x["price"])
    return strong[:12] + other[:4]


def ai_verify_offers(prod: dict, candidates: list[dict], state: dict, primary_q: str) -> tuple[list[dict], list[dict], list[dict]]:
    if not GEMINI_API_KEY or not candidates:
        return [], [], []

    cache = state.setdefault("ai_offer_cache", {})
    to_check = []
    cached_results = {}

    pool = _select_ai_candidate_pool(prod, candidates, primary_q)
    for idx, o in enumerate(pool):
        ckey = _offer_cache_key(prod, o)
        if ckey in cache:
            cached_results[idx] = cache[ckey]
        else:
            to_check.append((idx, ckey, o))

    if to_check:
        items_payload = [
            {
                "id": idx,
                "store": o["store"],
                "price_tl": o["price"],
                "title": o["title"],
                "url": o["link"][:120],
            }
            for idx, _, o in to_check
        ]
        target_desc = prod.get("canonical_name") or prod.get("search_query")
        must_have = prod.get("must_have") or []
        avoid = prod.get("avoid") or []
        ref_price = prod.get("reference_price")

        prompt = (
            "Sen bir ürün eşleştirme ve fiyat doğrulama denetçisisin.\n"
            f"HEDEF ÜRÜN: {target_desc}\n"
            f"ARAMA SORGULARI: {json.dumps(prod.get('search_queries') or [prod.get('search_query')], ensure_ascii=False)}\n"
            f"OLMASI GEREKENLER: {json.dumps(must_have, ensure_ascii=False)}\n"
            f"ELENMESİ GEREKENLER: {json.dumps(avoid, ensure_ascii=False)}\n"
            f"REFERANS FİYAT: {fmt_tl(ref_price)}\n\n"
            f"ADAY İLANLAR:\n{json.dumps(items_payload, ensure_ascii=False)}\n\n"
            "Her aday ilan için karar ver:\n"
            "- 'exact': Hedef ürünle birebir aynı model/set/parça sayısı ve sıfır ürün. "
            "(Not: Satıcı harf önekini atlayıp 'Philips 8156/10' yazdıysa bu da 'Philips XC8156/10' ile BİREBİR AYNIDIR -> exact.)\n"
            "- 'alternative': Yakın alt/üst model, farklı renk/set veya model kodu başlıkta belirsiz olan ama değerlendirilebilecek ihtimal.\n"
            "- 'reject': Farklı model kodu (örn. 8156 yerine 8057 veya /10 yerine /01), eksik parça, sadece aksesuar/filtre/yedek parça, teşhir/ikinci el veya tamamen başka ürün.\n\n"
            "Sadece şu JSON şemasını döndür:\n"
            '{"decisions": [{"id": 0, "status": "exact|alternative|reject", "reason": "maks 10 kelime Türkçe gerekçe"}]}'
        )
        ai_res = call_gemini_json(prompt, temperature=0.0)
        if ai_res and isinstance(ai_res.get("decisions"), list):
            dec_map = {}
            for d in ai_res["decisions"]:
                if isinstance(d, dict) and isinstance(d.get("id"), int):
                    status = str(d.get("status", "reject")).lower()
                    if status not in ("exact", "alternative", "reject"):
                        status = "reject"
                    dec_map[d["id"]] = {
                        "status": status,
                        "reason": str(d.get("reason", ""))[:100],
                    }
            for idx, ckey, _ in to_check:
                verdict = dec_map.get(idx)
                if verdict:
                    cache[ckey] = verdict
                    cached_results[idx] = verdict

    if not cached_results:
        return [], [], []

    exact, alternatives, rejected = [], [], []
    for idx, o in enumerate(pool):
        verdict = cached_results.get(idx)
        if not verdict:
            continue
        enriched = dict(o)
        enriched["ai_status"] = verdict["status"]
        enriched["ai_reason"] = verdict["reason"]
        if verdict["status"] == "exact":
            exact.append(enriched)
        elif verdict["status"] == "alternative":
            alternatives.append(enriched)
        else:
            rejected.append(enriched)

    exact.sort(key=lambda x: x["price"])
    alternatives.sort(key=lambda x: x["price"])
    return exact, alternatives, rejected


def ai_evaluate_deal(prod: dict, best: dict, reasons: list[str], alternatives: list[dict]) -> str:
    if not GEMINI_API_KEY:
        return ""

    alt_summary = [
        {"store": a["store"], "price": a["price"], "title": a["title"][:60], "reason": a.get("ai_reason", "")}
        for a in alternatives[:2]
    ]
    prompt = (
        "Sen bir akıllı alışveriş danışmanısın. Aşağıdaki fiyat/alarm verisini kullanıcı için "
        "en fazla 2 kısa, somut Türkçe cümleyle değerlendir (abartı yok, net ol; olası riskleri veya avantajı belirt).\n\n"
        f"Takip edilen ürün: {prod.get('canonical_name') or prod.get('search_query')}\n"
        f"Alarm sebepleri: {', '.join(reasons) if reasons else 'İlk tarama / analiz'}\n"
        f"Bulunan en ucuz ilan: {best['title']} — {fmt_tl(best['price'])} ({best['store']})\n"
        f"Önceki fiyat: {fmt_tl(prod.get('last_price'))} | En düşük: {fmt_tl(prod.get('lowest_price'))} | Hedef: {fmt_tl(prod.get('target_price'))}\n"
        f"Yakın alternatif ihtimaller: {json.dumps(alt_summary, ensure_ascii=False)}\n\n"
        'Sadece şu JSON formatında döndür: {"comment": "..."}'
    )
    res = call_gemini_json(prompt, temperature=0.2)
    return str(res.get("comment", "")).strip()[:320] if res else ""


def ai_evaluate_coupon(prod: dict, source_name: str, coupon_text: str) -> dict | None:
    if not GEMINI_API_KEY:
        return None

    target_desc = prod.get("canonical_name") or prod.get("search_query")
    prompt = (
        "Sen bir Türkiye e-ticaret kupon uzmanısın. Aşağıdaki fırsat/kupon mesajının, kullanıcının "
        "takip ettiği üründe kullanılma ihtimalini değerlendir.\n\n"
        f"TAKİP EDİLEN ÜRÜN: {target_desc}\n"
        f"GÜNCEL EN İYİ FİYAT: {fmt_tl(prod.get('last_price'))}\n"
        f"KAYNAK: {source_name}\n"
        f"FIRSAT / KUPON MESAJI: {coupon_text[:500]}\n\n"
        "Kurallar:\n"
        "- Mesaj aynı markanın tamamen başka bir ürünüyle ilgiliyse (örn. süpürge takip ederken ampul/tıraş makinesi indirimi) relevant=false yap.\n"
        "- Mesaj tam bu ürünle ilgiliyse veya bu ürünün kategorisinde/platformunda (n11 tık hızı, Trendyol/Hepsiburada genel veya küçük ev aletleri kuponu vb.) "
        "geçerli olma ihtimali varsa relevant=true yap.\n"
        "- probability: 'yüksek', 'orta' veya 'düşük'.\n"
        "- comment: 1-2 kısa cümle (kupon kodu varsa yaz, tahmini net faydayı veya alt limit şartını belirt).\n\n"
        'Sadece JSON döndür: {"relevant": true, "probability": "yüksek|orta|düşük", "comment": "..."}'
    )
    return call_gemini_json(prompt, temperature=0.1)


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


# ---------- Link Cozumleme ----------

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
    result = {"title": "", "description": "", "url": "", "trendyol_id": None}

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

            og_url_el = (
                soup.find("meta", property="og:url")
                or soup.find("link", rel="canonical")
            )
            cand_url = ""
            if og_url_el:
                cand_url = og_url_el.get("content") or og_url_el.get("href") or ""
            if not cand_url and not _is_country_redirect(final_u):
                cand_url = final_u

            ty_id = None
            for haystack in (cand_url, final_u, resp.text[:50000]):
                if not haystack:
                    continue
                m = re.search(r"-p-(\d{5,})", haystack)
                if m:
                    ty_id = m.group(1)
                    break

            raw_title = ""
            for attr, val in (("property", "og:title"), ("name", "twitter:title"), ("name", "title")):
                meta = soup.find("meta", attrs={attr: val})
                if meta and meta.get("content"):
                    raw_title = meta["content"].strip()
                    break
            if not raw_title and soup.title and soup.title.string:
                raw_title = soup.title.string.strip()

            raw_desc = ""
            for attr, val in (("property", "og:description"), ("name", "twitter:description"), ("name", "description")):
                meta = soup.find("meta", attrs={attr: val})
                if meta and meta.get("content"):
                    raw_desc = meta["content"].strip()
                    break

            cleaned_title = clean_product_title(raw_title)
            if cleaned_title and not is_gibberish_query(cleaned_title):
                result["title"] = cleaned_title
                result["description"] = raw_desc
                result["url"] = cand_url or raw_url
                result["trendyol_id"] = ty_id
                return result

            if ty_id and not result["trendyol_id"]:
                result["trendyol_id"] = ty_id
                result["url"] = cand_url or final_u
                result["description"] = raw_desc
        except Exception:
            continue

    return result


def resolve_url(session: cffi_requests.Session, url: str) -> str:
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
    preview = fetch_social_preview_metadata(raw_url)
    preview_title = preview["title"]
    preview_desc = preview["description"]
    preview_url = preview["url"]
    trendyol_id = preview["trendyol_id"]

    final_url = preview_url if (preview_url and not _is_country_redirect(preview_url)) else resolve_url(session, raw_url)
    parsed = urlparse(final_url)
    path = parsed.path.strip("/")
    host = parsed.netloc.lower()

    if not trendyol_id and "trendyol.com" in host:
        m = re.search(r"-p-(\d+)", path)
        if m:
            trendyol_id = m.group(1)

    api_title = ""
    if not preview_title and trendyol_id:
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
                api_title = f"{brand} {name}".strip()
        except Exception:
            pass

    best_raw_title = preview_title or api_title

    ai_info = ai_parse_product(best_raw_title, preview_desc, final_url, fallback_text)
    if ai_info:
        return {
            "final_url": final_url,
            "canonical_name": ai_info.get("canonical_name") or ai_info["search_query"],
            "search_query": ai_info["search_query"],
            "search_queries": ai_info["search_queries"],
            "trendyol_id": trendyol_id,
            "keywords": ai_info.get("coupon_keywords") or build_smart_query(ai_info["search_query"])[1],
            "must_have": ai_info.get("must_have") or [],
            "avoid": ai_info.get("avoid") or [],
            "ai_confidence": ai_info.get("confidence", "high"),
            "ai_note": ai_info.get("note", ""),
        }

    query, keywords, sq_list = "", "", []
    if best_raw_title and not is_gibberish_query(best_raw_title):
        query, keywords, sq_list = build_smart_query(best_raw_title, f"{preview_desc} {fallback_text}")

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

        cleaned_slug = re.sub(r"[-_]+", " ", unquote(slug)).strip()
        if cleaned_slug and not is_gibberish_query(cleaned_slug) and host not in ("ty.gl", "app.hb.biz", "amzn.eu"):
            query, keywords, sq_list = build_smart_query(cleaned_slug, fallback_text)

    if not query and fallback_text and not is_gibberish_query(fallback_text):
        query, keywords, sq_list = build_smart_query(fallback_text)

    return {
        "final_url": final_url,
        "canonical_name": best_raw_title or query,
        "search_query": query,
        "search_queries": sq_list or generate_compact_search_queries(query),
        "trendyol_id": trendyol_id,
        "keywords": keywords,
        "must_have": extract_model_codes(query),
        "avoid": [],
        "ai_confidence": "rule",
        "ai_note": "",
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


def _parse_akakce_html(html: str, query: str, ref_price: float | None, strict_filter: bool = True) -> list[dict]:
    offers = []
    soup = BeautifulSoup(html, "html.parser")
    for li in soup.select("ul#APL li, ul.pl_v9 li"):
        a_tag = li.select_one("a[href]")
        price_tag = li.select_one(".pt_v8, .pt_v9, span[class*='pt_']")
        if not a_tag or not price_tag:
            continue
        title = a_tag.get("title") or a_tag.get_text(" ", strip=True)
        price = parse_turkish_price(price_tag.get_text(" ", strip=True))
        if not price:
            continue
        if is_accessory(title, query):
            continue
        if strict_filter:
            if not matches_model_tokens(title, query):
                continue
            if ref_price and price < ref_price * 0.45:
                continue
        else:
            if not matches_brand(title, query):
                continue
            if ref_price and price < ref_price * 0.30:
                continue
        href = a_tag["href"]
        link = href if href.startswith("http") else f"https://www.akakce.com{href}"
        seller_el = li.select_one(".v_v8, span[class*='v_']")
        seller_name = seller_el.get_text(" ", strip=True) if seller_el else ""
        store_label = f"Akakçe ({seller_name})" if seller_name and len(seller_name) < 25 else "Akakçe"
        offers.append({"store": store_label, "title": title, "price": price, "link": link})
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


def get_product_search_queries(prod: dict) -> list[str]:
    base_q = (prod.get("search_query") or "").strip()
    saved = list(prod.get("search_queries") or [])
    return generate_compact_search_queries(base_q, saved)


# ---------- 1. Katman: Hizli Tarayicilar ----------

def scan_akakce(session: cffi_requests.Session, queries: list[str], primary_q: str, ref_price: float | None, strict_filter: bool = True) -> list[dict]:
    collected = []
    for q in queries[:4]:
        try:
            url = f"https://www.akakce.com/arama/?q={quote_plus(q)}"
            resp = session.get(url, timeout=15, headers=TR_HEADERS)
            if resp.status_code == 200:
                collected.extend(_parse_akakce_html(resp.text, primary_q, ref_price, strict_filter=strict_filter))
        except Exception:
            pass
    if not collected and len(queries) > 4:
        for q in queries[4:]:
            try:
                url = f"https://www.akakce.com/arama/?q={quote_plus(q)}"
                resp = session.get(url, timeout=15, headers=TR_HEADERS)
                if resp.status_code == 200:
                    res = _parse_akakce_html(resp.text, primary_q, ref_price, strict_filter=strict_filter)
                    if res:
                        collected.extend(res)
                        break
            except Exception:
                pass
    return collected


def _fetch_trendyol_sr(session: cffi_requests.Session, q: str, primary_q: str, ref_price: float | None, strict_filter: bool, sort_param: str = "") -> list[dict]:
    offers = []
    try:
        sst = f"&sst={sort_param}" if sort_param else ""
        url = (
            "https://public.trendyol.com/discovery-web-searchgw-service/v2/api/infinite-scroll/sr"
            f"?q={quote_plus(q)}{sst}&pi=1&storefrontId=1&culture=tr-TR"
        )
        resp = session.get(url, timeout=15, headers=TR_HEADERS, cookies=TR_COOKIES)
        if resp.status_code != 200:
            return []
        for item in resp.json().get("result", {}).get("products", [])[:24]:
            title = f"{item.get('brand', {}).get('name', '')} {item.get('name', '')}".strip()
            price_obj = item.get("price", {})
            price = parse_turkish_price(price_obj.get("discountedPrice") or price_obj.get("sellingPrice"))
            if not price or is_accessory(title, primary_q):
                continue
            if strict_filter:
                if not matches_model_tokens(title, primary_q):
                    continue
                if ref_price and price < ref_price * 0.45:
                    continue
            else:
                if not matches_brand(title, primary_q):
                    continue
                if ref_price and price < ref_price * 0.30:
                    continue
            item_url = item.get("url", "")
            link = f"https://www.trendyol.com{item_url}" if item_url.startswith("/") else item_url
            offers.append({"store": "Trendyol", "title": title, "price": price, "link": link})
    except Exception:
        pass
    return offers


def scan_trendyol_search(session: cffi_requests.Session, queries: list[str], primary_q: str, ref_price: float | None, strict_filter: bool = True) -> list[dict]:
    collected = []
    for idx, q in enumerate(queries[:4]):
        if idx >= 3 and len(collected) >= 3:
            break
        # Once alaka sirasiyla cek (ucuz aksesuar yigini asil urunu gizlemesin), ardindan ucuzdan pahaliya
        rel = _fetch_trendyol_sr(session, q, primary_q, ref_price, strict_filter, sort_param="")
        collected.extend(rel)
        asc = _fetch_trendyol_sr(session, q, primary_q, ref_price, strict_filter, sort_param="PRICE_BY_ASC")
        collected.extend(asc)
    return collected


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
            brand = (result.get("brand") or {}).get("name", "")
            full_name = f"{brand} {result.get('name', '')}".strip()
            offers.append({"store": "Trendyol (Doğrudan)", "title": full_name, "price": best_p, "link": url})
        if selling and discounted and discounted < selling:
            coupons.append(f"Sepette indirim: {fmt_tl(selling)} -> {fmt_tl(discounted)}")
        for promo in result.get("promotions", []):
            if promo.get("name"):
                coupons.append(f"Trendyol Kampanya: {promo['name']}")
    except Exception:
        pass
    return offers, coupons


def scan_direct_fast(session: cffi_requests.Session, url: str) -> list[dict]:
    if not is_product_page_url(url):
        return []
    try:
        resp = session.get(url, timeout=15, headers=TR_HEADERS, cookies=TR_COOKIES)
        if resp.status_code == 200 and not _is_country_redirect(str(resp.url)):
            return _parse_direct_page_html(resp.text, url)
    except Exception:
        pass
    return []


# ---------- 2. Katman: Playwright (Gercek Chrome Yedek Motoru) ----------

def scan_with_playwright(prod: dict, queries: list[str], strict_filter: bool = True) -> list[dict]:
    offers = []
    if not queries:
        return []
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return []

    ref = prod.get("reference_price")
    primary_q = queries[0]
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

            for q in queries[:3]:
                try:
                    ak_url = f"https://www.akakce.com/arama/?q={quote_plus(q)}"
                    page.goto(ak_url, wait_until="domcontentloaded", timeout=25000)
                    page.wait_for_timeout(2500)
                    res = _parse_akakce_html(page.content(), primary_q, ref, strict_filter=strict_filter)
                    if res:
                        offers.extend(res)
                except Exception:
                    pass

            direct_urls = [u for u in [prod.get("original_url", "")] + list(prod.get("extra_urls") or []) if is_product_page_url(u)]
            for u in direct_urls[:3]:
                try:
                    page.goto(u, wait_until="domcontentloaded", timeout=25000)
                    page.wait_for_timeout(3000)
                    direct = _parse_direct_page_html(page.content(), u)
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


def find_best_offers(session: cffi_requests.Session, prod: dict, state: dict) -> dict:
    use_ai = bool(GEMINI_API_KEY)
    strict = not use_ai
    ref = prod.get("reference_price")
    queries = get_product_search_queries(prod)
    primary_q = queries[0] if queries else (prod.get("search_query") or "")

    raw_offers, coupons = [], []

    if queries:
        raw_offers.extend(scan_akakce(session, queries, primary_q, ref, strict_filter=strict))
        raw_offers.extend(scan_trendyol_search(session, queries, primary_q, ref, strict_filter=strict))

    if prod.get("trendyol_id"):
        ty_url = prod.get("trendyol_url") or prod["original_url"]
        ty_offers, ty_coupons = scan_trendyol_detail(session, prod["trendyol_id"], ty_url)
        raw_offers.extend(ty_offers)
        coupons.extend(ty_coupons)

    all_direct_urls = [prod.get("original_url", "")] + list(prod.get("extra_urls") or [])
    for u in all_direct_urls:
        if not is_product_page_url(u):
            continue
        if prod.get("trendyol_id") and "trendyol.com" in u.lower():
            continue
        raw_offers.extend(scan_direct_fast(session, u))

    if not raw_offers:
        raw_offers.extend(scan_with_playwright(prod, queries, strict_filter=strict))

    unique = []
    seen_keys = set()
    for o in sorted(raw_offers, key=lambda x: x["price"]):
        key = (o["store"], round(o["price"], 2), normalize_url_for_compare(o["link"]) or o["link"])
        if key not in seen_keys:
            seen_keys.add(key)
            unique.append(o)

    if use_ai and unique:
        exact, alternatives, rejected = ai_verify_offers(prod, unique, state, primary_q)
        if exact or alternatives or rejected:
            return {
                "exact": exact,
                "alternatives": alternatives,
                "rejected": rejected,
                "coupons": coupons,
                "used_ai": True,
            }

    rule_exact = [
        o for o in unique
        if not is_accessory(o["title"], primary_q)
        and matches_model_tokens(o["title"], primary_q)
        and not (ref and o["price"] < ref * 0.45)
    ]
    return {
        "exact": rule_exact,
        "alternatives": [],
        "rejected": [],
        "coupons": coupons,
        "used_ai": False,
    }


# ---------- Kupon ve Sicak Firsat Takibi (En Fazla 2 Saatlik + AI Destekli) ----------

def _coupon_hash_keys(prod: dict, prefix: str, suffix_data: str) -> tuple[str, str]:
    uid = prod.get("uid") or str(prod["id"])
    primary = hashlib.sha256(f"{prefix}:uid:{uid}:{suffix_data}".encode()).hexdigest()
    legacy = hashlib.sha256(f"{prefix}:{prod['id']}:{suffix_data}".encode()).hexdigest()
    return primary, legacy


def _match_and_notify_coupon(
    state: dict,
    seen: set,
    source_name: str,
    text: str,
    link: str,
    published_utc: datetime | None,
) -> None:
    # Sadece en fazla 2 saatlik (MAX_COUPON_AGE_HOURS) taze firsat ve kuponlari kabul et
    fresh, age_label = is_fresh_coupon(published_utc)
    if not fresh:
        return

    low = text.lower()
    if not any(w in low for w in ("kupon", "kod", "indirim", "tık hızı", "sepette", "fırsat")):
        return

    is_general_coupon = any(g in low for g in GENERAL_COUPON_TRIGGERS)

    for prod in state["products"]:
        kws = [k.strip().lower() for k in prod.get("coupon_keywords", "").split(",") if k.strip()]
        keyword_hit = any(kw in low for kw in kws)

        if not keyword_hit and not (GEMINI_API_KEY and is_general_coupon):
            continue

        c_hash, legacy_hash = _coupon_hash_keys(prod, source_name, f"{link}:{text[:80]}")
        if c_hash in seen or legacy_hash in seen:
            continue

        seen.add(c_hash)
        state["seen_coupons"].append(c_hash)

        ai_comment = ""
        prob_badge = ""
        if GEMINI_API_KEY:
            ev = ai_evaluate_coupon(prod, source_name, text)
            if ev is not None:
                if not ev.get("relevant") or str(ev.get("probability", "")).lower() == "düşük":
                    continue
                prob_badge = f" [AI İhtimal: {ev.get('probability', 'orta').upper()}]"
                ai_comment = str(ev.get("comment", "")).strip()

        short_text = re.sub(r"\s+", " ", text).strip()[:260]
        ai_block = f"\nAI Değerlendirmesi: {ai_comment}\n" if ai_comment else "\n"
        send_tg(
            f"KUPON / FIRSAT ({source_name} • {age_label}){prob_badge}\n"
            f"Ürün: #{prod['id']} {prod.get('canonical_name') or prod['search_query']}\n\n"
            f"{short_text}\n"
            f"{ai_block}"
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
                time_el = wrap.select_one("a.tgme_widget_message_date time[datetime], time[datetime]")
                if not text_el or not time_el:
                    continue
                pub_dt = parse_iso_utc(time_el.get("datetime", ""))
                msg_text = text_el.get_text(" ", strip=True)
                msg_link = link_el["href"] if link_el and link_el.get("href") else f"https://t.me/{channel}"
                _match_and_notify_coupon(state, seen, f"@{channel}", msg_text, msg_link, pub_dt)
        except Exception:
            continue

    for feed_url in DEFAULT_RSS_FEEDS + EXTRA_FEEDS:
        try:
            parsed = feedparser.parse(feed_url)
            source = urlparse(feed_url).netloc.replace("www.", "")
            for entry in parsed.entries[:20]:
                pub_dt = parse_feed_entry_utc(entry)
                title = entry.get("title", "")
                summary = entry.get("summary", "")
                link = entry.get("link", feed_url)
                _match_and_notify_coupon(state, seen, source, f"{title} {summary}", link, pub_dt)
        except Exception:
            continue


# ---------- Telegram Komutlari ----------

def _send_product_list(state: dict) -> None:
    if not state["products"]:
        send_tg("Liste boş. Bir ürün linki veya /ekle komutu göndererek başla.")
        return
    lines = []
    for p in state["products"]:
        extra_cnt = len(p.get("extra_urls") or [])
        link_badge = f" (+{extra_cnt} ek link)" if extra_cnt else ""
        sq_list = get_product_search_queries(p)
        sq_text = " | ".join(sq_list[:4]) if sq_list else (p.get("search_query") or "—")
        lines.append(
            f"#{p['id']} | {p.get('canonical_name') or p['search_query'] or '(İsim belirlenemedi)'}{link_badge}\n"
            f"  Aramalar: {sq_text}\n"
            f"  Güncel: {fmt_tl(p.get('last_price'))} ({p.get('last_store') or '—'})\n"
            f"  En Düşük: {fmt_tl(p.get('lowest_price'))} | Hedef: {fmt_tl(p.get('target_price'))}\n"
            f"  Kupon kelimeleri: {p.get('coupon_keywords') or '—'}"
        )
    send_tg("\n\n".join(lines))


def process_telegram_inbox(session: cffi_requests.Session, state: dict) -> None:
    offset = state.get("last_update_id", 0) + 1
    data = tg_call("getUpdates", {"offset": offset, "timeout": 1})
    requested_list = False

    for upd in data.get("result", []):
        state["last_update_id"] = max(state.get("last_update_id", 0), upd["update_id"])
        msg = upd.get("message") or {}
        if (msg.get("chat") or {}).get("id") != ALLOWED_CHAT_ID:
            continue
        text = (msg.get("text") or "").strip()
        if not text:
            continue

        if text.startswith(("/start", "/yardim")):
            ai_status = "AÇIK (Gemini)" if GEMINI_API_KEY else "KAPALI (GEMINI_API_KEY eklenmemiş)"
            send_tg(
                f"Fiyat ve Kupon Takip Botu Aktif\n"
                f"Yapay Zeka Denetimi: {ai_status}\n"
                f"Kupon/Fırsat Tazelik Sınırı: Son {MAX_COUPON_AGE_HOURS:g} saat\n\n"
                "• Link at (sonuna hedef fiyat yazabilirsin): https://... 15000\n"
                "  (Kısa model kodlarıyla çoklu arama yapar; aynı ürün tekrar gelirse otomatik birleştirir)\n"
                "• /ekle Philips XC8156/10 — Link olmadan doğrudan model adıyla takip et\n"
                "• /liste — Takip edilen ürünler ve arama sorguları\n"
                "• /analiz 1 — AI ile ürünün tüm ilan ve ihtimallerini raporla\n"
                "• /hedef 1 14500 — Hedef fiyat belirle\n"
                "• /sorgu 1 Philips XC8156/10 — Arama adını düzelt ve yeniden tara\n"
                "• /kupon 1 philips, 8156, süpürge — Kupon kelimelerini ayarla\n"
                "• /sil 1 2 — Ürünü sil (kalanlar otomatik 1, 2, 3... diye yeniden sıralanır)"
            )
        elif text.startswith("/liste"):
            requested_list = True
        elif text.startswith("/analiz"):
            parts = text.split()
            if len(parts) >= 2 and parts[1].isdigit():
                pid = int(parts[1])
                found = False
                for p in state["products"]:
                    if p["id"] == pid:
                        p["force_analysis"] = True
                        found = True
                        break
                if not found:
                    send_tg(f"#{pid} numaralı ürün bulunamadı. /liste ile kontrol et.")
            else:
                send_tg("Kullanım: /analiz 1")
        elif text.startswith("/ekle"):
            parts = text.split(maxsplit=1)
            if len(parts) < 2 or not parts[1].strip():
                send_tg("Kullanım: /ekle Philips XC8156/10")
            else:
                raw_q = parts[1].strip()
                ai_info = ai_parse_product(raw_q, "", "", raw_q)
                if ai_info:
                    q = ai_info["search_query"]
                    sq_list = ai_info["search_queries"]
                    cname = ai_info.get("canonical_name") or raw_q
                    kws = ai_info.get("coupon_keywords") or build_smart_query(q)[1]
                else:
                    q, kws, sq_list = build_smart_query(raw_q)
                    cname = raw_q

                info = {
                    "final_url": f"https://www.akakce.com/arama/?q={quote_plus(q)}",
                    "canonical_name": cname,
                    "search_query": q,
                    "search_queries": sq_list,
                    "trendyol_id": None,
                    "keywords": kws,
                    "must_have": (ai_info.get("must_have") if ai_info else extract_model_codes(q)) or [],
                    "avoid": (ai_info.get("avoid") if ai_info else []) or [],
                    "ai_confidence": (ai_info.get("confidence") if ai_info else "rule"),
                    "ai_note": (ai_info.get("note") if ai_info else ""),
                }
                dup = find_duplicate_product(state, info)
                if dup is not None:
                    merge_into_existing_product(dup, info, None)
                else:
                    pid = state["next_id"]
                    state["next_id"] += 1
                    state["products"].append({
                        "id": pid,
                        "uid": uuid.uuid4().hex[:12],
                        "original_url": info["final_url"],
                        "extra_urls": [],
                        "canonical_name": info["canonical_name"],
                        "search_query": info["search_query"],
                        "search_queries": info["search_queries"],
                        "queries_optimized": True,
                        "must_have": info["must_have"],
                        "avoid": info["avoid"],
                        "ai_confidence": info["ai_confidence"],
                        "ai_note": info["ai_note"],
                        "trendyol_id": None,
                        "target_price": None,
                        "reference_price": None,
                        "lowest_price": None,
                        "last_price": None,
                        "last_store": None,
                        "last_url": None,
                        "coupon_keywords": info["keywords"],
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
                        ai_info = ai_parse_product(new_q, "", "", new_q)
                        if ai_info:
                            p["search_query"] = ai_info["search_query"]
                            p["search_queries"] = ai_info["search_queries"]
                            p["canonical_name"] = ai_info.get("canonical_name") or new_q
                            p["must_have"] = ai_info.get("must_have") or []
                            p["avoid"] = ai_info.get("avoid") or []
                            p["coupon_keywords"] = ai_info.get("coupon_keywords") or build_smart_query(new_q)[1]
                        else:
                            sq, kws, sq_list = build_smart_query(new_q)
                            p["search_query"] = sq or new_q
                            p["search_queries"] = sq_list or generate_compact_search_queries(new_q)
                            p["canonical_name"] = new_q
                            p["must_have"] = extract_model_codes(new_q)
                            p["avoid"] = []
                            p["coupon_keywords"] = kws
                        p["queries_optimized"] = True
                        p["reference_price"] = None
                        p["lowest_price"] = None
                        p["last_price"] = None
                        p["just_added"] = True
                        send_tg(
                            f"#{pid} arama sorguları güncellendi: {' | '.join(p['search_queries'][:4])}\n"
                            "AI doğrulamasıyla yeniden taranıyor..."
                        )
                        break
            else:
                send_tg("Kullanım: /sorgu 1 Philips XC8156/10")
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
                send_tg("Kullanım: /kupon 1 philips, 8156, süpürge, küçük ev aletleri")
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
            url_match = re.search(r"(https?://\S+)", text, flags=re.IGNORECASE)
            if url_match:
                raw_url = re.sub(r"^https?://", lambda m: m.group(0).lower(), url_match.group(1), flags=re.IGNORECASE)
                after_url = text[url_match.end():].strip()
                target = None
                if after_url and re.fullmatch(r"[\d.,]+\s*(?:tl|₺)?", after_url, flags=re.IGNORECASE):
                    target = parse_turkish_price(after_url)

                fallback_title = clean_share_text(text, url_match.group(1))
                info = extract_product_info(session, raw_url, fallback_text=fallback_title)

                dup = find_duplicate_product(state, info)
                if dup is not None:
                    merge_into_existing_product(dup, info, target)
                else:
                    pid = state["next_id"]
                    state["next_id"] += 1
                    ty_url = info["final_url"] if (info["trendyol_id"] and "trendyol.com" in info["final_url"].lower()) else None
                    state["products"].append({
                        "id": pid,
                        "uid": uuid.uuid4().hex[:12],
                        "original_url": info["final_url"],
                        "extra_urls": [],
                        "trendyol_url": ty_url,
                        "canonical_name": info["canonical_name"],
                        "search_query": info["search_query"],
                        "search_queries": info["search_queries"],
                        "queries_optimized": True,
                        "must_have": info["must_have"],
                        "avoid": info["avoid"],
                        "ai_confidence": info["ai_confidence"],
                        "ai_note": info["ai_note"],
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

    # 1) Onceden state.json'da birikmis cift urunleri otomatik birlestir
    dedup_notes = deduplicate_existing_products(state)
    # 2) Bosluklari kapat (1, 2, 3...)
    reindex_changes = reindex_products(state)
    # 3) Eski uzun aciklamali sorgulari kisa coklu aramaya cevir
    opt_notes = optimize_existing_products(state)

    if dedup_notes:
        send_tg("Mükerrer ürünler otomatik birleştirildi:\n" + "\n".join(dedup_notes))
    if reindex_changes and not requested_list:
        shift_lines = "\n".join(
            f"• #{old_i} → #{new_i} | {name}"
            for old_i, new_i, name in reindex_changes
        )
        send_tg(f"Sıra numaraları güncellendi:\n{shift_lines}")
    if opt_notes and not requested_list:
        send_tg("Mevcut ürünlerin arama sorguları sadeleştirildi:\n" + "\n".join(opt_notes))

    if requested_list:
        _send_product_list(state)


# ---------- Ana Tarama Dongusu ----------

def _send_analysis_report(p: dict, scan_res: dict) -> None:
    exact = scan_res["exact"]
    alts = scan_res["alternatives"]
    rejected = scan_res["rejected"]
    name = p.get("canonical_name") or p["search_query"]
    sq_list = get_product_search_queries(p)

    lines = [
        f"AI ÜRÜN ANALİZ RAPORU (#{p['id']})",
        f"Hedef Ürün: {name}",
        f"Kullanılan Kısa Aramalar: {' | '.join(sq_list[:4])}",
    ]
    if p.get("must_have"):
        lines.append(f"Zorunlu Kriterler: {', '.join(p['must_have'])}")

    if exact:
        lines.append("\nOnaylanan Birebir İlanlar:")
        for o in exact[:4]:
            r = f" [{o['ai_reason']}]" if o.get("ai_reason") else ""
            lines.append(f"• {o['store']}: {fmt_tl(o['price'])} — {o['title'][:45]}{r}")
    else:
        lines.append("\nOnaylanan Birebir İlan: Bulunamadı")

    if alts:
        lines.append("\nDeğerlendirilebilecek Alternatif İhtimaller:")
        for a in alts[:3]:
            r = f" ({a['ai_reason']})" if a.get("ai_reason") else ""
            lines.append(f"• {a['store']}: {fmt_tl(a['price'])} — {a['title'][:45]}{r}")

    if rejected:
        lines.append(f"\nAI Tarafından Elenen İlanlar ({len(rejected)} adet):")
        for rej in rejected[:3]:
            r = f" ({rej['ai_reason']})" if rej.get("ai_reason") else ""
            lines.append(f"• {fmt_tl(rej['price'])} — {rej['title'][:40]}{r}")

    if exact:
        comment = ai_evaluate_deal(p, exact[0], ["Manuel analiz"], alts)
        if comment:
            lines.append(f"\nAI Değerlendirmesi:\n{comment}")
        lines.append(f"\nEn ucuz onaylı link: {exact[0]['link']}")

    send_tg("\n".join(lines))


def run_scans(session: cffi_requests.Session, state: dict) -> None:
    seen = set(state.get("seen_coupons", []))

    for p in state["products"]:
        force_analysis = p.pop("force_analysis", False)
        is_merged = p.pop("just_merged", False)
        merge_notes = p.pop("merge_notes", [])
        scan_res = find_best_offers(session, p, state)
        offers = scan_res["exact"]
        alternatives = scan_res["alternatives"]
        rejected = scan_res["rejected"]
        coupons = scan_res["coupons"]
        sq_list = get_product_search_queries(p)

        if force_analysis:
            _send_analysis_report(p, scan_res)

        if not offers:
            p["fail_count"] = p.get("fail_count", 0) + 1
            if p.pop("just_added", False):
                name_hint = p.get("canonical_name") or p["search_query"] or "(kısa linkten ürün adı okunamadı)"
                alt_block = ""
                if alternatives:
                    alt_lines = "\n".join(
                        f"• {a['store']}: {fmt_tl(a['price'])} — {a['title'][:45]} ({a.get('ai_reason', '')})"
                        for a in alternatives[:3]
                    )
                    alt_block = f"\n\nAI'ın bulduğu yakın ihtimaller:\n{alt_lines}"
                send_tg(
                    f"Ürün #{p['id']} eklendi ancak '{name_hint}' için birebir eşleşen ilan onaylanamadı.\n"
                    f"Denenen kısa aramalar: {' | '.join(sq_list[:4])}"
                    f"{alt_block}\n\n"
                    f"Model adını netleştirip yeniden taratmak için: /sorgu {p['id']} Marka Model Adı"
                )
            elif is_merged:
                send_tg(
                    f"Mevcut ürünle birleştirildi (#{p['id']}) — yeni numara açılmadı.\n"
                    f"Ürün: {p.get('canonical_name') or p['search_query']}\n"
                    f"İşlem: {', '.join(merge_notes)}\n"
                    f"Son bilinen fiyat: {fmt_tl(p.get('last_price'))} ({p.get('last_store') or '—'})"
                )
            elif p["fail_count"] == 5:
                send_tg(f"UYARI: #{p['id']} ({p['search_query']}) 5 kez üst üste onaylı ilan bulamadı.")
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
            top_lines = "\n".join(
                f"• {o['store']}: {fmt_tl(o['price'])} — {o['title'][:45]}"
                for o in offers[:4]
            )
            ai_tag = " [AI Onaylı]" if scan_res["used_ai"] else ""
            extra_notes = []
            if p.get("ai_confidence") == "low":
                extra_notes.append(f"AI Uyarısı: Linkten üründen tam emin olamadım; yanlışsa `/sorgu {p['id']} Marka Model` ile düzelt.")
            if rejected:
                extra_notes.append(f"AI Kontrolü: {len(rejected)} uyumsuz/aksesuar ilanı elendi.")
            if alternatives:
                alt0 = alternatives[0]
                extra_notes.append(
                    f"Yakın ihtimal: {fmt_tl(alt0['price'])} ({alt0['title'][:38]} — {alt0.get('ai_reason', '')})"
                )
            deal_comment = ai_evaluate_deal(p, best, [], alternatives) if scan_res["used_ai"] else ""
            if deal_comment:
                extra_notes.append(f"AI Notu: {deal_comment}")

            notes_block = ("\n\n" + "\n".join(extra_notes)) if extra_notes else ""
            send_tg(
                f"Takibe alındı (#{p['id']}){ai_tag}\n"
                f"Ürün: {p.get('canonical_name') or p['search_query']}\n"
                f"Kısa aramalar: {' | '.join(sq_list[:4])}\n"
                f"Hedef fiyat: {fmt_tl(target)}\n"
                f"Kupon kelimeleri: {p['coupon_keywords']}\n\n"
                f"Onaylanan en iyi fiyatlar:\n{top_lines}"
                f"{notes_block}\n\n"
                f"En ucuz link: {best['link']}\n"
                f"(Detaylı kontrol için /analiz {p['id']})"
            )
        elif is_merged:
            top_lines = "\n".join(
                f"• {o['store']}: {fmt_tl(o['price'])} — {o['title'][:45]}"
                for o in offers[:4]
            )
            send_tg(
                f"Bu ürün zaten listede (#{p['id']}) — yeni numara açılmadı, birleştirildi.\n"
                f"Ürün: {p.get('canonical_name') or p['search_query']}\n"
                f"Kısa aramalar: {' | '.join(sq_list[:4])}\n"
                f"İşlem: {', '.join(merge_notes)}\n"
                f"Hedef fiyat: {fmt_tl(target)}\n\n"
                f"Güncel en iyi fiyatlar:\n{top_lines}\n\n"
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
                deal_comment = ai_evaluate_deal(p, best, reasons, alternatives) if scan_res["used_ai"] else ""
                ai_line = f"\nAI Değerlendirmesi: {deal_comment}\n" if deal_comment else "\n"
                send_tg(
                    f"ALARM: {' | '.join(reasons)}\n"
                    f"Ürün: {p.get('canonical_name') or p['search_query']} (#{p['id']})\n"
                    f"Yeni Fiyat: {fmt_tl(new_price)} ({best['store']})\n"
                    f"Önceki Fiyat: {fmt_tl(old_price)}\n"
                    f"Eşleşen ilan: {best['title'][:70]}"
                    f"{ai_line}"
                    f"Link: {best['link']}"
                )

        for c_text in coupons:
            c_hash, legacy_hash = _coupon_hash_keys(p, "ty", c_text)
            if c_hash not in seen and legacy_hash not in seen:
                seen.add(c_hash)
                state["seen_coupons"].append(c_hash)
                send_tg(
                    f"MAĞAZA KUPONU (#{p['id']} - {p.get('canonical_name') or p['search_query']})\n"
                    f"{c_text}\nLink: {p.get('trendyol_url') or p['original_url']}"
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
