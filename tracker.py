import calendar
import email.utils
import hashlib
import json
import os
import re
import statistics
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, quote_plus, unquote, urljoin, urlparse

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
AI_CACHE_VERSION = "v6"
PRICE_SCHEMA_VERSION = 3

FALLBACK_GEMINI_MODELS = [
    m for m in [
        GEMINI_MODEL_OVERRIDE,
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-flash-latest",
        "gemini-3-flash-preview",
        "gemini-2.0-flash",
        "gemini-1.5-flash-latest",
    ]
    if m
]

DISCOVERED_GEMINI_ENDPOINTS: list[tuple[str, str]] | None = None
LAST_AI_STATUS = "Henüz çağrılmadı"

MIN_DAILY_CHANNEL_POSTS = int(os.getenv("MIN_DAILY_CHANNEL_POSTS", "10"))

# Varsayilan Turkiye firsat/kupon Telegram kanallari (erisilemeyenler 2 turda otomatik pasife alinir)
DEFAULT_TG_CHANNELS = [
    "indirimin_kralicelerii",
    "firsatmerkezi",
    "donanimhabersicakfirsatlar",
    "kuponla",
    "indirimbakanligi",
    "indirimkaplani",
    "sicakfirsatlar",
    "firsatavcisi",
    "indirimhabercisi",
    "kampanyavadisi",
    "indirimkusu",
    "amazonfirsatlari",
    "indirimdelisi",
    "firsatkolik",
    "indirimvar",
    "kuponavcisi",
    "indirimperisi",
    "firsatbufirsat",
    "firsatkosesi",
    "indirimrehberi",
    "indirimcanavari",
    "indirimbulucu",
    "firsatyagmuru",
    "indirimler",
    "firsatdunyasi",
]
DEFAULT_RSS_FEEDS = [
    "https://forum.donanimarsivi.com/forumlar/Sicakfirsatlar/index.rss",
    "https://techolay.net/sosyal/bolum/sicak-firsatlar.186/index.rss",
]

EXTRA_FEEDS = [u.strip() for u in os.getenv("COUPON_FEEDS", "").split(",") if u.strip()]
EXTRA_TG_CHANNELS = [
    c.strip().lstrip("@").lower()
    for c in os.getenv("TG_CHANNELS", "").split(",")
    if c.strip()
]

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

OUT_OF_STOCK_PHRASES = (
    "tükendi", "tukendi", "stokta yok", "stok tükendi", "stok tukendi",
    "temin edilemiyor", "satışa kapalı", "satisa kapali", "out of stock",
    "gelince haber ver",
)

STRICT_ACCESSORY_PHRASES = (
    "uyumlu", "yedek parça", "yedek parca", "yedek filtre", "yedek bez",
    "yedek başlık", "yedek baslik", "yedek batarya", "yedek pil", "yedek fırça",
    "yedek firca", "yedek hortum", "yedek boru", "yedek mop", "yedek ped",
    "filtre seti", "filtre paketi", "motor filtresi", "hepa filtre seti",
    "şarj aleti", "sarj aleti", "şarj cihazı", "sarj cihazi", "şarj adaptörü",
    "sarj adaptoru", "şarj kablosu", "sarj kablosu", "güç adaptörü", "guc adaptoru",
    "mop bezi", "mop pedi", "mop ped", "paspas bezi", "mikrofiber bez",
    "toz torbası", "toz torbasi", "süpürge torbası", "supurge torbasi",
    "süpürge başlığı", "supurge basligi", "süpürge hortumu", "supurge hortumu",
    "fırça rulosu", "firca rulosu", "rulo fırça", "rulo firca",
    "duvar askısı", "duvar askisi", "askı aparatı", "aski aparati",
    "koruyucu kılıf", "koruyucu kilif", "silikon kılıf", "silikon kilif",
    "tutma sapı", "tutma sapi", "çıkarılabilir sap", "cikarilabilir sap",
    "cam kapak", "cam kapağı", "cam kapagi",
    "için filtre", "icin filtre", "için başlık", "icin baslik",
    "için batarya", "icin batarya", "için adaptör", "icin adaptor",
    "için bez", "icin bez", "için mop", "icin mop",
    "süpürge bataryası", "supurge bataryasi", "süpürge pili", "supurge pili",
)

ACCESSORY_STANDALONE_WORDS = (
    "adaptör", "adaptor", "kılıf", "kilif", "yedek",
    "batarya", "bataryası", "bataryasi", "pili", "akü", "aküsü", "akusu",
)

PART_ONLY_PHRASES = (
    "hepa filtre", "filtresi", "toz haznesi", "su haznesi", "su tankı", "su tanki",
)

MAIN_DEVICE_WORDS = (
    "süpürge", "supurge", "makinesi", "makine", "tencere", "tava", "seti",
    "televizyon", "telefon", "bilgisayar", "tablet", "kulaklık", "kulaklik",
    "buzdolabı", "buzdolabi", "çamaşır", "camasir", "bulaşık", "bulasik",
    "fırın", "firin", "kombi", "klima", "ütü", "utu", "kahve", "blender",
    "monitör", "monitor", "laptop", "notebook", "yazıcı", "yazici",
)

CATEGORY_GROUPS = {
    "vacuum": ("süpürge", "supurge", "speedpro", "aqua plus", "dikey süpürge", "robot süpürge"),
    "lighting": ("ampul", "ledbulb", "led bulb", "led spot", "avize", "abajur", "lamba", "armatür", "armatur", "projektör", "projektor", "gu10", "e27", "e14"),
    "cookware": ("tencere", "tava", "sahan", "düdüklü", "duduklu", "ingenio", "wok", "krep", "çaydanlık", "caydanlik"),
    "personal_care": ("tıraş", "tiras", "epilatör", "epilator", "lumea", "diş fırçası", "dis fircasi", "saç kurutma", "sac kurutma", "saç düzleştirici", "sac duzlestirici", "saç şekillendirici", "sac sekillendirici"),
    "coffee_tea": ("kahve makinesi", "espresso", "lattego", "çay makinesi", "cay makinesi", "kettle", "su ısıtıcı", "su isitici"),
    "iron": ("ütü", "utu", "buhar kazanlı", "buhar kazanli"),
    "kitchen_small": ("airfryer", "fritöz", "fritoz", "blender", "mikser", "tost makinesi", "ekmek kızartma", "mutfak robotu"),
    "laundry_dish": ("çamaşır makinesi", "camasir makinesi", "kurutma makinesi", "bulaşık makinesi", "bulasik makinesi"),
    "fridge_oven": ("buzdolabı", "buzdolabi", "derin dondurucu", "ankastre fırın", "davlumbaz"),
    "tv_audio": ("televizyon", "smart tv", "oled tv", "qled", "soundbar", "kulaklık", "kulaklik"),
    "hvac": ("kombi", "klima", "ısı pompası", "isi pompasi", "hava temizleyici", "nemlendirici"),
}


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
    "kirmizi", "inox", "çelik", "celik", "parça", "parca", "adet", "titanyum",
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
    "amazon kupon", "pazarama kupon", "idefix kupon", "vatan indirim",
    "mediamarkt", "teknosa", "evidea", "koçtaş", "küçük ev alet", "kucuk ev alet",
)

NON_PRICE_CLAUSE_PATTERNS = [
    r"(?:peşin\s+fiyatına|pesin\s+fiyatina)\s+\d+\s*(?:taksit|ay|[x×])\s*(?:[x×]\s*)?\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?\s*(?:tl|₺)?",
    r"(?:aylık|aylik|ayda)\s*:?\s*\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?\s*(?:tl|₺)(?:\s*taksit(?:li|le|lerle)?)?",
    r"\d+\s*[x×]\s*\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?\s*(?:tl|₺)?",
    r"\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?\s*(?:tl|₺)\s*[x×]\s*\d+\s*(?:ay|taksit)?",
    r"\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?\s*(?:tl|₺)\s*(?:'?(?:den|dan|ye|ya))?\s*(?:başlayan|baslayan)?\s*(?:taksit(?:li|le|lerle)?|aylık|aylik|indirim|kupon|puan|hepsipara|bonus|kazan|kargo|alt\s*limit|üzeri|uzeri)",
    r"(?:taksit(?:li|le|lerle)?|hepsipara|puan|bonus|kupon|indirim|kazan|kargo|alt\s*limit)\s*:?\s*\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?\s*(?:tl|₺)",
]

RETAIL_STORES = [
    {
        "key": "hepsiburada",
        "name": "Hepsiburada",
        "base_url": "https://www.hepsiburada.com",
        "url_tpl": "https://www.hepsiburada.com/ara?q={q}",
        "card_sel": "li[class*='productListContent'], div[data-test-id='product-card-item'], article",
        "title_sel": "h3[data-test-id='product-card-name'], h2[data-test-id='title-1'], h3, a[title]",
        "price_sel": "[data-test-id='final-price-1'], [data-test-id='price-current-price'], [data-test-id='default-price'], div[class*='price-module_finalPrice']",
    },
    {
        "key": "n11",
        "name": "n11",
        "base_url": "https://www.n11.com",
        "url_tpl": "https://www.n11.com/arama?q={q}",
        "card_sel": "li.column, div.pro, li[class*='product']",
        "title_sel": "h3.productName, a.plink, h3",
        "price_sel": "span.newPrice ins, ins, span[class*='price']",
    },
    {
        "key": "amazon",
        "name": "Amazon TR",
        "base_url": "https://www.amazon.com.tr",
        "url_tpl": "https://www.amazon.com.tr/s?k={q}",
        "card_sel": "div[data-component-type='s-search-result']",
        "title_sel": "h2 a span, h2 span",
        "price_sel": "span.a-price span.a-offscreen",
    },
    {
        "key": "vatan",
        "name": "Vatan Bilgisayar",
        "base_url": "https://www.vatanbilgisayar.com",
        "url_tpl": "https://www.vatanbilgisayar.com/arama/{q_path}/",
        "card_sel": "div.product-list--list-page, div.product-list",
        "title_sel": "div.product-list__product-name h3, div.product-list__product-name, a.product-list__link",
        "price_sel": "span.product-list__price, div.product-list__cost span.product-list__price",
    },
    {
        "key": "mediamarkt",
        "name": "MediaMarkt",
        "base_url": "https://www.mediamarkt.com.tr",
        "url_tpl": "https://www.mediamarkt.com.tr/tr/search.html?query={q}",
        "card_sel": "div[data-test='mms-product-card'], article[data-test*='product'], article",
        "title_sel": "p[data-test='product-title'], a[data-test='mms-product-list-item-link'], h2, h3",
        "price_sel": "div[data-test='mms-price'], span[data-test*='price']",
    },
    {
        "key": "teknosa",
        "name": "Teknosa",
        "base_url": "https://www.teknosa.com",
        "url_tpl": "https://www.teknosa.com/arama/?s={q}",
        "card_sel": "div.prd, div[data-product-name]",
        "title_sel": "h3.prd-title, a.prd-link",
        "price_sel": "span.prc-last, span.prc",
    },
    {
        "key": "evidea",
        "name": "Evidea",
        "base_url": "https://www.evidea.com",
        "url_tpl": "https://www.evidea.com/list/?search_text={q}",
        "card_sel": "div.product-item, div.product-card, article.product-item, li.product-item",
        "title_sel": "a.product-name, h3.product-name, div.product-name a, h3",
        "price_sel": "div.product-price, span.product-price, div.price-sales, span.price",
    },
    {
        "key": "koctas",
        "name": "Koçtaş",
        "base_url": "https://www.koctas.com.tr",
        "url_tpl": "https://www.koctas.com.tr/search?q={q}",
        "card_sel": "div.product-item, div.prd, article[class*='product'], li.product-list-item",
        "title_sel": "div.product-title, a.product-name, h3, h2",
        "price_sel": "div.price-new, span.price-new, div.product-price, span.price",
    },
    {
        "key": "pazarama",
        "name": "Pazarama",
        "base_url": "https://www.pazarama.com",
        "url_tpl": "https://www.pazarama.com/arama?q={q}",
        "card_sel": "div.product-card, div[class*='ProductCard'], article",
        "title_sel": "div[class*='line-clamp'], h3, a[title]",
        "price_sel": "div[class*='text-huge'], div[class*='price'], span[class*='price']",
    },
    {
        "key": "idefix",
        "name": "İdefix",
        "base_url": "https://www.idefix.com",
        "url_tpl": "https://www.idefix.com/arama?q={q}",
        "card_sel": "div[class*='product-card'], article, div.box-line-2",
        "title_sel": "a[title], h3, div[class*='title']",
        "price_sel": "div[class*='price'], span[class*='price']",
    },
    {
        "key": "pttavm",
        "name": "PTTAVM",
        "base_url": "https://www.pttavm.com",
        "url_tpl": "https://www.pttavm.com/arama?q={q}",
        "card_sel": "div.product-list-box-container, div[class*='product-card'], article",
        "title_sel": "h2, h3, a[title]",
        "price_sel": "div.price-box-price, span[class*='price'], div[class*='price']",
    },
    {
        "key": "ciceksepeti",
        "name": "ÇiçekSepeti",
        "base_url": "https://www.ciceksepeti.com",
        "url_tpl": "https://www.ciceksepeti.com/arama?query={q}",
        "card_sel": "div.products__item, div[class*='product-card'], article",
        "title_sel": "p.products__item-title, h3, a[title]",
        "price_sel": "div.price--now, span.price, div[class*='price']",
    },
    {
        "key": "epey",
        "name": "Epey",
        "base_url": "https://www.epey.com",
        "url_tpl": "https://www.epey.com/ara/?s={q}",
        "card_sel": "ul.metin, li.urun, div.urun",
        "title_sel": "a.urunadi, li.adi a, h3 a",
        "price_sel": "li.fiyat a, span.fiyat, a.fiyat",
    },
    {
        "key": "a101",
        "name": "A101 Ekstra",
        "base_url": "https://www.a101.com.tr",
        "url_tpl": "https://www.a101.com.tr/list/?search_text={q}",
        "card_sel": "article.product-card, div.product-card, li.col-md-4",
        "title_sel": "h3.name, a.name-price, h3",
        "price_sel": "span.current, div.prices span",
    },
    {
        "key": "karaca",
        "name": "Karaca",
        "base_url": "https://www.karaca.com",
        "url_tpl": "https://www.karaca.com/search?q={q}",
        "card_sel": "div.product-item, div.product-card, article",
        "title_sel": "a.product-name, h3, h2",
        "price_sel": "div.product-price, span.product-price, span.price",
    },
    {
        "key": "boyner",
        "name": "Boyner",
        "base_url": "https://www.boyner.com.tr",
        "url_tpl": "https://www.boyner.com.tr/search?q={q}",
        "card_sel": "div[class*='product-item'], div[class*='ProductCard'], article",
        "title_sel": "h3, a[title], div[class*='name']",
        "price_sel": "div[class*='price'], span[class*='price']",
    },
]

TOTAL_STORE_COUNT = 3 + len(RETAIL_STORES)


# ---------- Durum ve Yardimcilar ----------

def load_state() -> dict:
    if STATE_FILE.exists():
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        data.setdefault("last_update_id", 0)
        data.setdefault("next_id", 1)
        data.setdefault("products", [])
        data.setdefault("seen_coupons", [])
        data.setdefault("seen_alt_deals", [])
        data.setdefault("custom_tg_channels", [])
        data.setdefault("disabled_tg_channels", [])
        data.setdefault("tg_channel_stats", {})
        if data.get("ai_cache_version") != AI_CACHE_VERSION:
            data["ai_offer_cache"] = {}
            data["ai_cache_version"] = AI_CACHE_VERSION
        else:
            data.setdefault("ai_offer_cache", {})

        # Eski yanlis eslesen (orn. SimpleCook 1X 6.173 TL) fiyat gecmisini tek seferlik temizle
        if data.get("price_schema_version", 1) < PRICE_SCHEMA_VERSION:
            for p in data["products"]:
                p["last_price"] = None
                p["lowest_price"] = None
                p["reference_price"] = None
                p["last_store"] = None
                p["last_url"] = None
            data["price_schema_version"] = PRICE_SCHEMA_VERSION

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
        "seen_alt_deals": [],
        "custom_tg_channels": [],
        "disabled_tg_channels": [],
        "tg_channel_stats": {},
        "ai_offer_cache": {},
        "ai_cache_version": AI_CACHE_VERSION,
        "price_schema_version": PRICE_SCHEMA_VERSION,
    }


def save_state(state: dict) -> None:
    state["seen_coupons"] = state.get("seen_coupons", [])[-600:]
    state["seen_alt_deals"] = state.get("seen_alt_deals", [])[-300:]
    cache = state.get("ai_offer_cache", {})
    if len(cache) > 500:
        keys_to_keep = list(cache.keys())[-500:]
        state["ai_offer_cache"] = {k: cache[k] for k in keys_to_keep}
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def reindex_products(state: dict) -> list[tuple[int, int, str]]:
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
    if host in ("akakce.com", "cimri.com", "epey.com") and path in ("/arama", "/ara"):
        return ""
    return f"{host}{path}"


def is_product_page_url(url: str) -> bool:
    if not url or _is_country_redirect(url):
        return False
    parsed = urlparse(url)
    host = parsed.netloc.lower().replace("www.", "")
    path = parsed.path.rstrip("/").lower()
    if host in ("akakce.com", "cimri.com", "epey.com") and path in ("/arama", "/ara"):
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
    raw = re.sub(r"\s*([,.])\s*", r"\1", str(price_text))
    s = re.sub(r"[^\d.,]", "", raw)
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


def strip_non_price_clauses(text: str) -> str:
    s = re.sub(r"\s*([,.])\s*", r"\1", text or "")
    for pat in NON_PRICE_CLAUSE_PATTERNS:
        s = re.sub(pat, " ", s, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", s).strip()


def extract_cash_price_from_text(text: str) -> float | None:
    cleaned = strip_non_price_clauses(text)
    matches = re.findall(r"(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d{3,6}(?:,\d{1,2})?)\s*(?:TL|₺)", cleaned, flags=re.IGNORECASE)
    prices = [p for m in matches if (p := parse_turkish_price(m)) and p >= 50]
    if not prices:
        return None
    max_p = max(prices)
    plausible = [p for p in prices if p >= max_p * 0.45]
    return min(plausible) if plausible else max_p


def is_out_of_stock_text(text: str) -> bool:
    low = (text or "").lower()
    return any(p in low for p in OUT_OF_STOCK_PHRASES)


def is_accessory(title: str, query: str) -> bool:
    t_low, q_low = title.lower(), query.lower()

    for phrase in STRICT_ACCESSORY_PHRASES:
        if phrase not in q_low and re.search(rf"(?<![a-zğüşöçı]){re.escape(phrase)}(?![a-zğüşöçı])", t_low):
            return True

    for word in ACCESSORY_STANDALONE_WORDS:
        if word not in q_low and re.search(rf"(?<![a-zğüşöçı]){re.escape(word)}(?![a-zğüşöçı])", t_low):
            return True

    if any(w in t_low for w in ("süpürge", "supurge")) and "mah" not in q_low:
        if re.search(r"\b\d{3,5}\s*mah\b", t_low):
            return True

    if "pil" not in q_low and re.search(r"(?<![a-zğüşöçı])pil(?![a-zğüşöçı])", t_low):
        if not re.search(r"\bpil\s*(?:ömrü|omru|süresi|suresi|kapasitesi|göstergesi)\b", t_low):
            return True

    has_main_device = any(dw in t_low for dw in MAIN_DEVICE_WORDS)
    if not has_main_device:
        for phrase in PART_ONLY_PHRASES:
            if phrase not in q_low and re.search(rf"(?<![a-zğüşöçı]){re.escape(phrase)}(?![a-zğüşöçı])", t_low):
                return True

    return False


def detect_product_categories(text: str) -> set[str]:
    low = (text or "").lower()
    cats = set()
    for cname, words in CATEGORY_GROUPS.items():
        for w in words:
            if re.search(rf"(?<![a-zğüşöçı0-9]){re.escape(w)}(?![a-zğüşöçı0-9])", low):
                cats.add(cname)
                break
    return cats


def categories_conflict(target_text: str, cand_title: str) -> bool:
    """Hedef urun bir kategoride (orn. supurge), aday ilan baska bir kategoride (orn. ampul/kahve) ise True doner."""
    t_cats = detect_product_categories(target_text)
    if not t_cats:
        return False
    c_cats = detect_product_categories(cand_title)
    if not c_cats:
        return False
    return len(t_cats & c_cats) == 0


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
    if not text:
        return set()
    cleaned = strip_marketing_fluff(text).lower()
    raw_tokens = re.findall(r"[a-z0-9ğüşöçı]+", cleaned)
    return {
        t for t in raw_tokens
        if len(t) >= 2 and t not in GENERIC_PRODUCT_WORDS and not t.isdigit() and not re.fullmatch(r"\d+x", t)
    }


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


def _series_token_in_title(tok: str, title_compact: str) -> bool:
    """'unlimitedone' gibi birlesik seri adini 'unlimited' veya 'unlimited one' ile eslestirir."""
    if tok in title_compact:
        return True
    if len(tok) >= 7 and tok[:7] in title_compact:
        return True
    return False


def matches_model_tokens(title: str, query: str) -> bool:
    """
    Birebir urun eslesmesi:
    - Marka tutmali
    - Parca/kapasite ve kaplama seviyesi (12 parca vs 6 parca, 6X vs 1X/2X/3X/5X) catismamali
    - Model kodu varsa (XC8156/10) model kodu tutmali
    - Model kodu yoksa (Tefal Ingenio UnlimitedOne 6X 12 Parca) ayirt edici seri kelimeleri ('ingenio', 'unlimited...') tutmali!
    """
    title_low = title.lower()
    compact = re.sub(r"[^a-z0-9ğüşöçı]", "", title_low)

    if not matches_brand(title, query):
        return False

    q_specs = extract_spec_tags(query)
    t_specs = extract_spec_tags(title)
    for unit in ("parca", "gb", "tb", "kg", "x"):
        qs = {s for s in q_specs if s.endswith(unit)}
        ts = {s for s in t_specs if s.endswith(unit)}
        if qs and ts and qs != ts:
            return False
        if qs and unit == "parca" and not ts:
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

    # Model kodu olmayan urunlerde ayirt edici seri kelimelerini zorunlu tut (SimpleCook / Exception / Ultimate elenir!)
    brand = extract_brand_word(query)
    series_tokens = [
        t for t in extract_core_series_tokens(query)
        if t != brand and len(t) >= 3 and not re.fullmatch(r"\d+(?:parca|gb|tb|kg|lt|cm|w|x)", t)
    ]
    if series_tokens:
        if not all(_series_token_in_title(tok, compact) for tok in series_tokens):
            return False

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
        r"\s*[-|•]\s*Cimri.*$",
        r"\s*[-|•]\s*Vatan\s*Bilgisayar.*$",
        r"\s*[-|•]\s*MediaMarkt.*$",
        r"\s*[-|•]\s*Teknosa.*$",
        r"\s*[-|•]\s*Evidea.*$",
        r"\s*[-|•]\s*Koçtaş.*$",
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
    words = text.split()
    if len(words) <= max_words:
        return text
    m_spec = re.search(r"\b(\d+\s*(?:parça|parca|gb|tb|lt|kg|cm))\b", text, flags=re.IGNORECASE)
    short = " ".join(words[:max_words])
    if m_spec and m_spec.group(1).lower() not in short.lower():
        base_words = words[: max(2, max_words - 2)]
        short = f"{' '.join(base_words)} {m_spec.group(1)}"
    return re.sub(r"\s+", " ", short).strip()


def generate_compact_search_queries(primary_query: str, extra_queries: list[str] | None = None, brand_hint: str = "") -> list[str]:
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
        add(_preserve_spec_when_truncating(stripped, 6))
        if len(stripped.split()) > 4:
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


# ---------- Zaman / Tazelik Kontrolu ----------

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
    if published_utc is None:
        return False, ""
    now = now_utc or datetime.now(timezone.utc)
    age_sec = (now - published_utc).total_seconds()
    if age_sec < -300 or age_sec > MAX_COUPON_AGE_SECONDS:
        return False, ""
    mins = max(1, int(age_sec // 60))
    if mins < 60:
        return True, f"{mins} dk önce"
    hours = mins // 60
    rem = mins % 60
    return True, (f"{hours} sa {rem} dk önce" if rem else f"{hours} sa önce")


# ---------- Yapay Zeka Katmani (Otomatik Model Kesfi — 404 Korumali) ----------

EXCLUDED_MODEL_SUBSTRINGS = (
    "embedding", "imagen", "veo", "aqa", "tts", "audio", "live",
    "robotics", "computer-use", "deep-research", "vision", "image",
    "gemma", "learnlm", "bison", "gecko",
)


def _rank_gemini_model(model_id: str) -> tuple:
    low = model_id.lower()
    is_flash = 1 if "flash" in low else 0
    not_lite = 1 if "lite" not in low else 0
    is_stable = 1 if not any(tag in low for tag in ("exp", "preview")) else 0
    m_ver = re.search(r"gemini-(\d+)(?:\.(\d+))?", low)
    ver = (int(m_ver.group(1)), int(m_ver.group(2) or 0)) if m_ver else (0, 0)
    is_latest_alias = 1 if "latest" in low else 0
    return (is_flash, ver, is_stable, not_lite, is_latest_alias)


def discover_gemini_endpoints() -> list[tuple[str, str]]:
    """
    Google Gemini API'ye 'su an bu anahtarla hangi modeller aktif?' diye sorar.
    Boylece model isimleri degisse veya eski surum kaldirilsa bile HTTP 404 hatasi vermez!
    Donus: [(api_version, model_id), ...]
    """
    global DISCOVERED_GEMINI_ENDPOINTS, LAST_AI_STATUS
    if DISCOVERED_GEMINI_ENDPOINTS is not None:
        return DISCOVERED_GEMINI_ENDPOINTS

    if not GEMINI_API_KEY:
        DISCOVERED_GEMINI_ENDPOINTS = []
        return []

    found: list[tuple[str, str]] = []
    seen = set()

    if GEMINI_MODEL_OVERRIDE:
        found.append(("v1beta", GEMINI_MODEL_OVERRIDE))
        seen.add(GEMINI_MODEL_OVERRIDE)

    list_errors = []
    for api_ver in ("v1beta", "v1"):
        url = f"https://generativelanguage.googleapis.com/{api_ver}/models?key={GEMINI_API_KEY}&pageSize=100"
        try:
            resp = cffi_requests.get(url, timeout=15)
            if resp.status_code != 200:
                err_msg = ""
                try:
                    err_msg = (resp.json().get("error") or {}).get("message", "")[:70]
                except Exception:
                    pass
                list_errors.append(f"{api_ver}:HTTP{resp.status_code} {err_msg}".strip())
                continue

            models = resp.json().get("models") or []
            usable = []
            for m in models:
                methods = m.get("supportedGenerationMethods") or []
                if "generateContent" not in methods:
                    continue
                name = str(m.get("name", ""))
                mid = name.split("/")[-1]
                low = mid.lower()
                if not low.startswith("gemini-"):
                    continue
                if any(bad in low for bad in EXCLUDED_MODEL_SUBSTRINGS):
                    continue
                usable.append(mid)

            usable.sort(key=_rank_gemini_model, reverse=True)
            for mid in usable[:6]:
                if mid not in seen:
                    seen.add(mid)
                    found.append((api_ver, mid))
            if found:
                break
        except Exception as e:
            list_errors.append(f"{api_ver}:{type(e).__name__}")
            continue

    # Kesif basarisiz olduysa yedek liste ekle
    if not found:
        if list_errors:
            LAST_AI_STATUS = f"KEŞİF HATASI ({list_errors[0]})"
        for mid in FALLBACK_GEMINI_MODELS:
            if mid not in seen:
                seen.add(mid)
                found.append(("v1beta", mid))
                found.append(("v1", mid))

    DISCOVERED_GEMINI_ENDPOINTS = found
    return found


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
    global LAST_AI_STATUS
    if not GEMINI_API_KEY:
        LAST_AI_STATUS = "KAPALI (GEMINI_API_KEY yok)"
        return None

    endpoints = discover_gemini_endpoints()
    if not endpoints:
        return None

    errors = []
    for api_ver, model in endpoints[:5]:
        url = f"https://generativelanguage.googleapis.com/{api_ver}/models/{model}:generateContent?key={GEMINI_API_KEY}"
        for use_json_mime in (True, False):
            gen_cfg = {"temperature": temperature}
            if use_json_mime and api_ver == "v1beta":
                gen_cfg["responseMimeType"] = "application/json"
            payload = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": gen_cfg,
            }
            try:
                resp = cffi_requests.post(url, json=payload, timeout=18)
                if resp.status_code != 200:
                    err_detail = ""
                    try:
                        err_detail = (resp.json().get("error") or {}).get("message", "")[:65]
                    except Exception:
                        pass
                    # 400 hatasi sadece responseMimeType'tan kaynaklaniyorsa duz metinle 1 kez daha dene
                    if resp.status_code == 400 and use_json_mime and "responseMimeType" in err_detail:
                        continue
                    errors.append(f"{model}:HTTP{resp.status_code} {err_detail}".strip())
                    break

                data = resp.json()
                candidates = data.get("candidates") or []
                if not candidates:
                    errors.append(f"{model}:empty")
                    break
                parts = (candidates[0].get("content") or {}).get("parts") or []
                non_thought = [p.get("text", "") for p in parts if not p.get("thought")]
                text = "".join(non_thought) if non_thought else "".join(p.get("text", "") for p in parts)
                parsed = _extract_json_object(text)
                if parsed is not None:
                    LAST_AI_STATUS = f"AKTİF ({model})"
                    return parsed
                errors.append(f"{model}:json_parse")
                break
            except Exception as e:
                errors.append(f"{model}:{type(e).__name__}")
                break

    if errors:
        LAST_AI_STATUS = f"HATA ({errors[0]})"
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
        "2. search_queries: Akakçe, Cimri, Vatan, MediaMarkt, Teknosa, Evidea, Koçtaş, Hepsiburada ve Trendyol'da "
        "farklı satıcıların yazdığı kısaltmaları yakalamak için 3-4 adet KISA arama sorgusu listesi üret.\n"
        "3. canonical_name: Kullanıcının Telegram'da göreceği temiz, kısa ama net ürün adı (en fazla 8 kelime).\n"
        "4. must_have: Eşleşen ilanda mutlaka bulunması gereken 1-3 kritik belirteç (örn. ['Philips', 'XC8156/10'] veya ['Tefal', 'Unlimited', '6X', '12 Parça']).\n"
        "5. avoid: Karışabilecek yanlış modeller, alt/üst seriler, batarya/filtre/yedek parçalar (maks 4 öğe).\n"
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
        cur_q = (p.get("search_query") or "").strip()
        cur_cname = (p.get("canonical_name") or "").strip()
        needs_clean_name = len(cur_cname) > 70 or cur_cname.endswith("360")
        if p.get("queries_optimized") and p.get("search_queries") and not needs_clean_name:
            continue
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
            if needs_clean_name:
                p["canonical_name"] = new_q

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
    urls_a = {normalize_url_for_compare(u) for u in [
        info_a.get("final_url", ""),
        info_a.get("original_url", ""),
        info_a.get("last_url", ""),
        *list(info_a.get("extra_urls") or []),
    ] if normalize_url_for_compare(u)}
    urls_b = _all_urls_of_product(prod_b)
    if urls_a and urls_b and (urls_a & urls_b):
        return True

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

    comp_a = re.sub(r"[^a-z0-9ğüşöçı]", "", q_a.lower())
    comp_b = re.sub(r"[^a-z0-9ğüşöçı]", "", q_b.lower())
    if comp_a and comp_b and len(comp_a) >= 6 and comp_a == comp_b:
        return True

    brand_a = extract_brand_word(q_a or cn_a)
    brand_b = extract_brand_word(q_b or cn_b)
    if not brand_a or not brand_b or brand_a != brand_b:
        return False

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
        return False

    specs_a = extract_spec_tags(full_a)
    specs_b = extract_spec_tags(full_b)
    for unit in ("parca", "gb", "tb", "kg", "lt", "cm", "x"):
        ua = {s for s in specs_a if s.endswith(unit)}
        ub = {s for s in specs_b if s.endswith(unit)}
        if ua and ub and ua != ub:
            return False

    toks_a = extract_core_series_tokens(full_a)
    toks_b = extract_core_series_tokens(full_b)
    if toks_a and toks_b:
        common = toks_a & toks_b
        smaller = min(len(toks_a), len(toks_b))
        if len(common) >= 2 and (len(common) / smaller) >= 0.75:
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

    if mark_merged:
        existing["just_merged"] = True
        existing["merge_notes"] = notes or ["mevcut kayıt korundu, güncel fiyatlar kontrol edildi"]
    return notes or ["mevcut kayıt korundu"]


def deduplicate_existing_products(state: dict) -> list[str]:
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


# ---------- AI Ilan Dogrulama & Mantikli Alt/Ust Model Oneri Motoru ----------

def _offer_cache_key(prod: dict, offer: dict) -> str:
    sig = f"{AI_CACHE_VERSION}|{prod.get('search_query')}|{offer['store']}|{offer['title']}"
    return hashlib.sha256(sig.lower().encode()).hexdigest()[:24]


def _select_ai_candidate_pool(prod: dict, candidates: list[dict], primary_q: str) -> list[dict]:
    """
    AI doğrulama havuzunu akıllı oluşturur:
    - Birebir model-uyumlu ilanlara öncelik verir (mağaza çeşitliliğiyle en fazla 14 ilan).
    - Alternatif (alt/üst model) havuzundan alakasız kategorileri (örn. süpürgede ampul/spot),
      farklı parça sayısını (örn. 12 parça sette tekli tava) ve mantıksız fiyat bandını (< %48 veya > %120)
      baştan ayıklar; hedef fiyata en yakın 1 alt / 1 üst modelleri AI'a gönderir.
    """
    target_ctx = f"{prod.get('canonical_name') or ''} {primary_q} {prod.get('coupon_keywords') or ''}"
    non_acc = [
        o for o in candidates
        if not is_accessory(o["title"], primary_q) and not categories_conflict(target_ctx, o["title"])
    ]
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

    # Gercekci fiyat referansi (birebir en ucuz ilandan, yoksa onceki fiyattan)
    price_anchor = None
    if strong:
        if len(strong) >= 2 and strong[0]["price"] < strong[1]["price"] * 0.50:
            price_anchor = strong[1]["price"]
        else:
            price_anchor = strong[0]["price"]
    else:
        price_anchor = prod.get("last_price") or prod.get("reference_price")

    diverse_strong = []
    overflow_strong = []
    store_counts: dict[str, int] = {}
    for o in strong:
        base_store = o["store"].split(" (")[0]
        cnt = store_counts.get(base_store, 0)
        if cnt < 3:
            diverse_strong.append(o)
            store_counts[base_store] = cnt + 1
        else:
            overflow_strong.append(o)

    # Alternatif havuzu: parca/kapasite ve mantikli fiyat bandi (%48 - %120) filtresi
    target_specs = extract_spec_tags(target_ctx)
    target_parca = {s for s in target_specs if s.endswith("parca")}
    target_series = extract_core_series_tokens(target_ctx)

    filtered_other = []
    for o in other:
        if target_parca:
            cand_parca = {s for s in extract_spec_tags(o["title"]) if s.endswith("parca")}
            if cand_parca != target_parca:
                continue
        if price_anchor and not (price_anchor * 0.48 <= o["price"] <= price_anchor * 1.20):
            continue
        filtered_other.append(o)

    # Hedef fiyata en yakin ve ortak seri/kategori kelimesi yuksek olanlari one al
    def alt_rank(o: dict) -> tuple:
        c_toks = extract_core_series_tokens(o["title"])
        overlap = len(target_series & c_toks)
        if price_anchor:
            rel_dist = abs(o["price"] - price_anchor) / price_anchor
        else:
            rel_dist = 0.0
        return (-overlap, rel_dist, o["price"])

    filtered_other.sort(key=alt_rank)

    diverse_other = []
    seen_t = set()
    for o in filtered_other:
        c_codes = extract_model_codes(o["title"])
        t_sig = ("|".join(c.lower() for c in c_codes)) if c_codes else re.sub(r"[^a-z0-9ğüşöçı]", "", o["title"].lower())[:48]
        if t_sig not in seen_t:
            seen_t.add(t_sig)
            diverse_other.append(o)
        if len(diverse_other) >= 6:
            break

    selected = (diverse_strong + overflow_strong)[:14]
    return selected + diverse_other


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
            "Sen bir Türkiye e-ticaret ürün eşleştirme ve fiyat-performans denetçisisin.\n"
            f"HEDEF ÜRÜN: {target_desc}\n"
            f"ANA MODEL / SORGU: {prod.get('search_query')}\n"
            f"KRİTİK BELİRTEÇLER: {json.dumps(must_have, ensure_ascii=False)}\n"
            f"REFERANS FİYAT: {fmt_tl(ref_price)}\n\n"
            f"ADAY İLANLAR:\n{json.dumps(items_payload, ensure_ascii=False)}\n\n"
            "Her aday ilan için şu 5 kategoriden birini seç:\n"
            "- 'exact': Hedef ürünle BİREBİR AYNI model kodu, aynı seri/kaplama seviyesi ve aynı parça/kapasite olan sıfır asıl ürün. "
            "(Örn. Tefal UnlimitedOne 6X 12 Parça için 'Tefal Titanyum Ingenio Unlimited 6X 12 Parça' -> exact; Philips XC8156/10 için 'Philips 8156/10' -> exact).\n"
            "- 'tier_lower': Aynı marka ve aynı parça sayısı/kategoride, hedefin TAM 1 ALT segmenti / en yakın alt modeli "
            "(örn. UnlimitedOne 6X 12 Parça için Exception 6X veya Expertise 5X 12 Parça; Philips XC8156/10 için XC8057/01 veya XC7057/01). "
            "DİKKAT: Çok düşük giriş seviyesi serileri (örn. 6X ararken SimpleCook 1X veya 2X) kesinlikle 'tier_lower' DEĞİL 'reject' yap!\n"
            "- 'tier_higher': Aynı marka ve aynı parça sayısı/kategoride, hedefin TAM 1 ÜST segmenti / yeni nesil üst modeli.\n"
            "- 'tier_same': Aynı kalite/model seviyesi ama farklı renk veya küçük aksesuar farkı.\n"
            "- 'reject': Batarya/pil, filtre/başlık/aksesuar, farklı parça sayısı (6 parça vs 12 parça), çok düşük giriş seviyesi seri, teşhir/ikinci el veya başka ürün.\n\n"
            "Sadece şu JSON şemasını döndür:\n"
            '{"decisions": [{"id": 0, "status": "exact|tier_lower|tier_higher|tier_same|reject", "reason": "maks 10 kelime Türkçe gerekçe"}]}'
        )
        ai_res = call_gemini_json(prompt, temperature=0.0)
        if ai_res and isinstance(ai_res.get("decisions"), list):
            valid_statuses = ("exact", "tier_lower", "tier_higher", "tier_same", "reject")
            dec_map = {}
            for d in ai_res["decisions"]:
                if isinstance(d, dict) and isinstance(d.get("id"), int):
                    status = str(d.get("status", "reject")).lower()
                    if status == "alternative":
                        status = "tier_lower"
                    if status not in valid_statuses:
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
        elif verdict["status"] in ("tier_lower", "tier_higher", "tier_same"):
            alternatives.append(enriched)
        else:
            rejected.append(enriched)

    exact.sort(key=lambda x: x["price"])
    alternatives.sort(key=lambda x: x["price"])
    return exact, alternatives, rejected


def filter_smart_alternatives(exact: list[dict], raw_alternatives: list[dict], prod: dict) -> list[dict]:
    """
    Sadece fiyati hedef urune gore MANTIKLI kalan 1 alt / 1 ust / benzer varyant modellerini secer:
    - 1 Alt Model (tier_lower): Birebir fiyattan en az %8 ucuz (ve sahte/giris seviyesi olmamasi icin >= %50) olmali.
    - 1 Ust Model (tier_higher): Birebir fiyattan ucuzsa veya en fazla %12 pahaliysa mantiklidir!
    - Benzer Varyant (tier_same): Birebir fiyattan en az %3 ucuzsa mantiklidir.
    """
    if not raw_alternatives:
        return []

    ref_price = exact[0]["price"] if exact else prod.get("last_price") or prod.get("reference_price")
    smart = []

    for a in raw_alternatives:
        status = a.get("ai_status", "tier_lower")
        price = a["price"]
        item = dict(a)

        if not ref_price:
            tag_map = {"tier_lower": "1 Alt Model", "tier_higher": "1 Üst Model", "tier_same": "Benzer Varyant"}
            item["alt_badge"] = tag_map.get(status, "Yakın Model")
            item["is_hot_alt"] = False
            smart.append(item)
            continue

        diff_tl = price - ref_price
        diff_pct = (diff_tl / ref_price) * 100.0

        if status == "tier_lower":
            # En az %8 daha ucuz ve en az piyasanin %50'si seviyesinde olmali
            if (ref_price * 0.50) <= price <= (ref_price * 0.92):
                item["alt_badge"] = f"1 Alt Model (%{abs(diff_pct):.1f} / {fmt_tl(abs(diff_tl))} ucuz)"
                # %15+ ucuzsa proaktif bildirim degerinde firsat!
                item["is_hot_alt"] = price <= (ref_price * 0.85)
                smart.append(item)
        elif status == "tier_higher":
            # Birebir fiyattan ucuzsa veya en fazla %12 farkla ust modele cikilabiliyorsa mantikli!
            if (ref_price * 0.65) <= price <= (ref_price * 1.12):
                if diff_tl <= 0:
                    item["alt_badge"] = f"1 Üst Model (DAHA UCUZ! %{abs(diff_pct):.1f})"
                    item["is_hot_alt"] = True
                else:
                    item["alt_badge"] = f"1 Üst Model (+%{diff_pct:.1f} / +{fmt_tl(diff_tl)} farkla)"
                    # +%7 veya daha az farkla ust model proaktif bildirime deger!
                    item["is_hot_alt"] = price <= (ref_price * 1.07)
                smart.append(item)
        elif status == "tier_same":
            if (ref_price * 0.65) <= price <= (ref_price * 0.97):
                item["alt_badge"] = f"Benzer Varyant (%{abs(diff_pct):.1f} ucuz)"
                item["is_hot_alt"] = price <= (ref_price * 0.90)
                smart.append(item)

    # Ust model firsatlarini ve en avantajli alt modelleri one cikar, tekrarli basliklari azalt
    smart.sort(key=lambda x: (0 if x.get("ai_status") == "tier_higher" else 1, x["price"]))
    deduped = []
    seen_titles = set()
    for s in smart:
        c_codes = extract_model_codes(s["title"])
        tsig = ("|".join(c.lower() for c in c_codes)) if c_codes else re.sub(r"[^a-z0-9ğüşöçı]", "", s["title"].lower())[:48]
        if tsig not in seen_titles:
            seen_titles.add(tsig)
            deduped.append(s)
    return deduped[:4]


def _rule_based_close_alternatives(unique: list[dict], exact: list[dict], prod: dict, primary_q: str) -> list[dict]:
    """AI gecici olarak ulasilamazsa, ayni marka + ayni parca sayisindaki 1 adim yakin X serilerini (orn. 5X/6X) alternatif olarak sunar."""
    if not exact:
        return []
    exact_links = {o["link"] for o in exact}
    q_specs = extract_spec_tags(primary_q)
    q_x = next((int(s[:-1]) for s in q_specs if s.endswith("x") and s[:-1].isdigit()), None)
    q_parca = {s for s in q_specs if s.endswith("parca")}

    alts = []
    for o in unique:
        if o["link"] in exact_links or is_accessory(o["title"], primary_q):
            continue
        if not matches_brand(o["title"], primary_q):
            continue
        t_specs = extract_spec_tags(o["title"])
        t_parca = {s for s in t_specs if s.endswith("parca")}
        if q_parca and t_parca != q_parca:
            continue
        if q_x is not None:
            t_x = next((int(s[:-1]) for s in t_specs if s.endswith("x") and s[:-1].isdigit()), None)
            if t_x is None or abs(t_x - q_x) > 1:
                continue
            item = dict(o)
            if t_x < q_x:
                item["ai_status"] = "tier_lower"
                item["ai_reason"] = f"{t_x}X serisi (1 alt kaplama seviyesi)"
            elif t_x > q_x:
                item["ai_status"] = "tier_higher"
                item["ai_reason"] = f"{t_x}X serisi (1 üst kaplama seviyesi)"
            else:
                item["ai_status"] = "tier_lower"
                item["ai_reason"] = f"Aynı {t_x}X seviyesinde farklı seri"
            alts.append(item)
    return alts


def ai_evaluate_deal(prod: dict, best: dict, reasons: list[str], alternatives: list[dict]) -> str:
    if not GEMINI_API_KEY:
        return ""

    alt_summary = [
        {"store": a["store"], "price": a["price"], "title": a["title"][:60], "badge": a.get("alt_badge", ""), "reason": a.get("ai_reason", "")}
        for a in alternatives[:2]
    ]
    prompt = (
        "Sen bir akıllı alışveriş danışmanısın. Aşağıdaki fiyat/alarm verisini kullanıcı için "
        "en fazla 2 kısa, somut Türkçe cümleyle değerlendir (abartı yok, net ol; mantıklı alt/üst model varsa kıyasla).\n\n"
        f"Takip edilen ürün: {prod.get('canonical_name') or prod.get('search_query')}\n"
        f"Alarm sebepleri: {', '.join(reasons) if reasons else 'İlk tarama / analiz'}\n"
        f"Bulunan en ucuz birebir ilan: {best['title']} — {fmt_tl(best['price'])} ({best['store']})\n"
        f"Önceki fiyat: {fmt_tl(prod.get('last_price'))} | En düşük: {fmt_tl(prod.get('lowest_price'))} | Hedef: {fmt_tl(prod.get('target_price'))}\n"
        f"Mantıklı alt/üst model önerileri: {json.dumps(alt_summary, ensure_ascii=False)}\n\n"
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
        "- Mesaj tam bu ürünle ilgiliyse veya bu ürünün kategorisinde/platformunda (n11 tık hızı, Trendyol/Hepsiburada/Pazarama/Vatan/MediaMarkt/Teknosa/Evidea/Koçtaş genel veya kategori kuponu vb.) "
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


# ---------- HTML / JSON Fiyat Ayristiricilar ----------

def _extract_prices_from_jsonld(obj) -> list[float]:
    prices = []
    if isinstance(obj, list):
        for el in obj:
            prices.extend(_extract_prices_from_jsonld(el))
    elif isinstance(obj, dict):
        avail = str(obj.get("availability", "")).lower()
        if "outofstock" in avail or "discontinued" in avail:
            return prices
        if obj.get("@type") in ("Product", "Offer", "AggregateOffer"):
            for key in ("lowPrice", "price"):
                p = parse_turkish_price(obj.get(key))
                if p:
                    prices.append(p)
        for v in obj.values():
            if isinstance(v, (dict, list)):
                prices.extend(_extract_prices_from_jsonld(v))
    return prices


def _extract_products_from_jsonld(obj, base_url: str, out: list[dict]) -> None:
    if isinstance(obj, list):
        for el in obj:
            _extract_products_from_jsonld(el, base_url, out)
    elif isinstance(obj, dict):
        otype = obj.get("@type")
        if otype == "Product":
            name = obj.get("name")
            offers_obj = obj.get("offers")
            url = obj.get("url") or ""
            prices = []
            if isinstance(offers_obj, dict):
                avail = str(offers_obj.get("availability", "")).lower()
                if "outofstock" not in avail and "discontinued" not in avail:
                    p = parse_turkish_price(offers_obj.get("lowPrice") or offers_obj.get("price"))
                    if p:
                        prices.append(p)
                    url = url or offers_obj.get("url") or ""
            elif isinstance(offers_obj, list):
                for of in offers_obj:
                    if not isinstance(of, dict):
                        continue
                    avail = str(of.get("availability", "")).lower()
                    if "outofstock" in avail or "discontinued" in avail:
                        continue
                    p = parse_turkish_price(of.get("lowPrice") or of.get("price"))
                    if p:
                        prices.append(p)
                    if not url and of.get("url"):
                        url = of.get("url")
            if isinstance(name, str) and len(name) >= 5 and prices:
                link = urljoin(base_url, str(url)) if url else base_url
                out.append({"title": name.strip(), "price": min(prices), "link": link, "verified": True})
        else:
            for v in obj.values():
                if isinstance(v, (dict, list)):
                    _extract_products_from_jsonld(v, base_url, out)


def _walk_embedded_product_json(obj, base_url: str, out: list[dict], depth: int = 0) -> None:
    if depth > 14 or len(out) >= 40:
        return
    if isinstance(obj, list):
        for el in obj[:40]:
            _walk_embedded_product_json(el, base_url, out, depth + 1)
    elif isinstance(obj, dict):
        if obj.get("inStock") is False or obj.get("isOutOfStock") is True or obj.get("stockStatus") == "OUT_OF_STOCK":
            return
        if any(k in obj for k in ("installmentCount", "monthlyPayment", "installmentAmount")):
            return
        title = obj.get("title") or obj.get("name") or obj.get("productName") or obj.get("displayName")
        price_val = (
            obj.get("discountedPrice")
            or obj.get("salePrice")
            or obj.get("minPrice")
            or obj.get("currentPrice")
            or obj.get("price")
            or obj.get("sellingPrice")
        )
        if isinstance(price_val, dict):
            price_val = (
                price_val.get("discountedPrice")
                or price_val.get("current")
                or price_val.get("value")
                or price_val.get("amount")
                or price_val.get("price")
            )
        if price_val is None and isinstance(obj.get("topOffers"), list) and obj["topOffers"]:
            first_of = obj["topOffers"][0]
            if isinstance(first_of, dict):
                price_val = first_of.get("price")

        raw_link = obj.get("url") or obj.get("slug") or obj.get("path") or obj.get("pdpUrl") or obj.get("link") or ""
        if isinstance(title, str) and len(title) >= 8 and price_val is not None and not isinstance(price_val, bool):
            p = parse_turkish_price(price_val)
            if p and p >= 50:
                link = urljoin(base_url, str(raw_link)) if raw_link else base_url
                out.append({"title": title.strip(), "price": p, "link": link, "verified": False})
        for k, v in obj.items():
            if str(k).lower() in ("installments", "installmentoptions", "paymentoptions", "creditoffers"):
                continue
            if isinstance(v, (dict, list)):
                _walk_embedded_product_json(v, base_url, out, depth + 1)


def _filter_store_items(raw_items: list[dict], store_name: str, query: str, ref_price: float | None, strict_filter: bool) -> list[dict]:
    offers = []
    for item in raw_items:
        title = (item.get("title") or "").strip()
        price = item.get("price")
        link = item.get("link") or ""
        if not title or not price or price < 50:
            continue
        if is_out_of_stock_text(title) or is_accessory(title, query):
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
        offers.append({
            "store": store_name,
            "title": title,
            "price": price,
            "link": link,
            "verified": bool(item.get("verified", False)),
        })
    return offers


def _parse_retail_store_html(html: str, store_cfg: dict, query: str, ref_price: float | None, strict_filter: bool = True, page_url: str = "") -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    base_url = store_cfg["base_url"]
    store_name = store_cfg["name"]
    raw_items = []

    for card in soup.select(store_cfg["card_sel"])[:30]:
        card_text = card.get_text(" ", strip=True)
        if is_out_of_stock_text(card_text):
            continue

        data_name = card.get("data-product-name") or card.get("data-name")
        data_price = card.get("data-product-price") or card.get("data-price")
        data_url = card.get("data-product-url") or card.get("data-url")

        title = (data_name or "").strip()
        if not title:
            t_el = card.select_one(store_cfg["title_sel"])
            if t_el:
                title = (t_el.get("title") or t_el.get_text(" ", strip=True)).strip()

        price = parse_turkish_price(data_price) if data_price else None
        is_explicit_price = bool(price)

        if not price:
            p_el = card.select_one(store_cfg["price_sel"])
            if p_el:
                raw_p = p_el.get("content") or p_el.get("value") or p_el.get_text(" ", strip=True)
                if not re.search(r"\b(?:taksit|ayda|aylık|aylik)\b|\d+\s*[x×]", raw_p, flags=re.IGNORECASE):
                    price = parse_turkish_price(raw_p)
                    is_explicit_price = bool(price)

        if not price:
            price = extract_cash_price_from_text(card_text)

        link = data_url or ""
        if not link:
            a_el = card.select_one("a[href]")
            if a_el and a_el.get("href"):
                link = a_el["href"]
        full_link = urljoin(base_url, link) if link else (page_url or base_url)

        if title and price:
            raw_items.append({"title": title, "price": price, "link": full_link, "verified": is_explicit_price})

    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
            _extract_products_from_jsonld(data, base_url, raw_items)
        except Exception:
            continue

    if not raw_items:
        next_script = soup.find("script", id="__NEXT_DATA__")
        if next_script and next_script.string:
            try:
                data = json.loads(next_script.string)
                _walk_embedded_product_json(data, base_url, raw_items)
            except Exception:
                pass

    return _filter_store_items(raw_items, store_name, query, ref_price, strict_filter)


def _parse_akakce_detail_html(html: str, page_url: str, query: str, ref_price: float | None, strict_filter: bool) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.select_one("h1")
    title = h1.get_text(" ", strip=True) if h1 else ""
    if not title and soup.title and soup.title.string:
        title = clean_product_title(soup.title.string)
    if not title or is_accessory(title, query):
        return []
    if strict_filter and not matches_model_tokens(title, query):
        return []
    if not strict_filter and not matches_brand(title, query):
        return []

    found_prices = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
            found_prices.extend(_extract_prices_from_jsonld(data))
        except Exception:
            continue

    for sel in ("#PL li .pt_v8", "#PL li .pt_v9", "ul#PL span[class*='pt_']", ".pt_v8", ".pt_v9"):
        for el in soup.select(sel)[:8]:
            p = parse_turkish_price(el.get_text(" ", strip=True))
            if p:
                found_prices.append(p)

    valid = [p for p in found_prices if p >= 100 and not (ref_price and p < ref_price * 0.30)]
    if not valid:
        return []

    return [{
        "store": "Akakçe (En Ucuz)",
        "title": title,
        "price": min(valid),
        "link": page_url,
        "verified": True,
    }]


def _parse_akakce_html(html: str, query: str, ref_price: float | None, strict_filter: bool = True, page_url: str = "") -> list[dict]:
    offers = []
    soup = BeautifulSoup(html, "html.parser")

    for li in soup.select("ul#APL li, ul#CPL li, ul.pl_v9 li, ul.pl_v8 li, li[data-pr]"):
        a_tag = li.select_one("a[href]")
        price_tag = li.select_one(".pt_v8, .pt_v9, span[class*='pt_']")
        if not a_tag or not price_tag:
            continue
        title = a_tag.get("title") or a_tag.get_text(" ", strip=True)
        price = parse_turkish_price(price_tag.get_text(" ", strip=True))
        if not price or is_accessory(title, query):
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
        offers.append({"store": store_label, "title": title, "price": price, "link": link, "verified": True})

    if not offers and page_url and ".html" in page_url.lower():
        offers.extend(_parse_akakce_detail_html(html, page_url, query, ref_price, strict_filter))

    return offers


def _parse_cimri_html(html: str, query: str, ref_price: float | None, strict_filter: bool = True) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    raw_items = []

    next_script = soup.find("script", id="__NEXT_DATA__")
    if next_script and next_script.string:
        try:
            data = json.loads(next_script.string)
            _walk_embedded_product_json(data, "https://www.cimri.com", raw_items)
        except Exception:
            pass

    if not raw_items:
        for art in soup.select("article, div[class*='ProductCard'], div[class*='product-card']"):
            a_tag = art.select_one("a[href]")
            if not a_tag:
                continue
            title = a_tag.get("title") or (art.select_one("h3, h2") or a_tag).get_text(" ", strip=True)
            p = extract_cash_price_from_text(art.get_text(" ", strip=True))
            if not p:
                continue
            href = a_tag["href"]
            link = href if href.startswith("http") else f"https://www.cimri.com{href}"
            raw_items.append({"title": title, "price": p, "link": link, "verified": True})

    return _filter_store_items(raw_items, "Cimri", query, ref_price, strict_filter)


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
        "[data-test-id='default-price']",
        "[data-test-id='price-current-price']",
        "[data-test-id='checkout-price']",
        "span#offering-price",
        ".newPrice ins",
        "input#productDisplayPrice",
        ".prc-dsc",
        "#corePrice_feature_div .a-offscreen",
        "span.product-list__price",
        "span.prc-last",
        "div.product-price",
    ]
    for sel in selectors:
        el = soup.select_one(sel)
        if el:
            raw = el.get("value") or el.get("content") or el.get_text(" ", strip=True)
            if re.search(r"\b(?:taksit|ayda|aylık|aylik)\b|\d+\s*[x×]", raw, flags=re.IGNORECASE):
                continue
            p = parse_turkish_price(raw)
            if p:
                found_prices.append(p)

    if not found_prices:
        return []

    max_p = max(found_prices)
    plausible = [p for p in found_prices if p >= max_p * 0.45]
    best_p = min(plausible) if plausible else max_p
    if best_p < 50:
        return []

    host = urlparse(url).netloc.replace("www.", "")
    title = soup.title.string.strip() if soup.title and soup.title.string else host
    return [{"store": host, "title": title, "price": best_p, "link": url, "verified": True}]


def get_product_search_queries(prod: dict) -> list[str]:
    base_q = (prod.get("search_query") or "").strip()
    saved = list(prod.get("search_queries") or [])
    return generate_compact_search_queries(base_q, saved)


# ---------- 1. Katman: 19 Kaynakli Paralel Hizli Tarayicilar ----------

def _http_get(url: str, timeout: int = 8, use_tr_cookies: bool = False):
    kwargs = {
        "impersonate": "chrome",
        "timeout": timeout,
        "headers": TR_HEADERS,
        "allow_redirects": True,
    }
    if use_tr_cookies:
        kwargs["cookies"] = TR_COOKIES
    return cffi_requests.get(url, **kwargs)


def scan_akakce(queries: list[str], primary_q: str, ref_price: float | None, strict_filter: bool = True) -> list[dict]:
    collected = []
    for q in queries[:3]:
        try:
            url = f"https://www.akakce.com/arama/?q={quote_plus(q)}"
            resp = _http_get(url)
            if resp.status_code == 200:
                collected.extend(
                    _parse_akakce_html(resp.text, primary_q, ref_price, strict_filter=strict_filter, page_url=str(resp.url))
                )
        except Exception:
            pass
    return collected


def scan_cimri(queries: list[str], primary_q: str, ref_price: float | None, strict_filter: bool = True) -> list[dict]:
    collected = []
    for q in queries[:2]:
        try:
            url = f"https://www.cimri.com/arama?q={quote_plus(q)}"
            resp = _http_get(url)
            if resp.status_code == 200:
                res = _parse_cimri_html(resp.text, primary_q, ref_price, strict_filter=strict_filter)
                collected.extend(res)
                if res:
                    break
        except Exception:
            pass
    return collected


def _fetch_trendyol_sr(q: str, primary_q: str, ref_price: float | None, strict_filter: bool, sort_param: str = "") -> list[dict]:
    offers = []
    try:
        sst = f"&sst={sort_param}" if sort_param else ""
        url = (
            "https://public.trendyol.com/discovery-web-searchgw-service/v2/api/infinite-scroll/sr"
            f"?q={quote_plus(q)}{sst}&pi=1&storefrontId=1&culture=tr-TR"
        )
        resp = _http_get(url, use_tr_cookies=True)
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
            offers.append({"store": "Trendyol", "title": title, "price": price, "link": link, "verified": True})
    except Exception:
        pass
    return offers


def scan_trendyol_search(queries: list[str], primary_q: str, ref_price: float | None, strict_filter: bool = True) -> list[dict]:
    collected = []
    for idx, q in enumerate(queries[:3]):
        if idx >= 2 and len(collected) >= 3:
            break
        collected.extend(_fetch_trendyol_sr(q, primary_q, ref_price, strict_filter, sort_param=""))
        collected.extend(_fetch_trendyol_sr(q, primary_q, ref_price, strict_filter, sort_param="PRICE_BY_ASC"))
    return collected


def _build_store_search_url(store_cfg: dict, query: str) -> str:
    q_enc = quote_plus(query)
    q_path = quote(query.replace("/", " "), safe="")
    return store_cfg["url_tpl"].format(q=q_enc, q_path=q_path)


def scan_retail_store(store_cfg: dict, queries: list[str], primary_q: str, ref_price: float | None, strict_filter: bool = True, target_ctx: str = "") -> list[dict]:
    collected = []
    for q in queries[:2]:
        try:
            url = _build_store_search_url(store_cfg, q)
            resp = _http_get(url, timeout=7)
            if resp.status_code != 200:
                # 403/429/503 engeli varsa ayni magazaya ikinci kez vakit harcama
                break
            res = _parse_retail_store_html(
                resp.text,
                store_cfg,
                primary_q,
                ref_price,
                strict_filter=strict_filter,
                page_url=str(resp.url),
            )
            if target_ctx:
                res = [o for o in res if not categories_conflict(target_ctx, o["title"])]
            if res:
                collected.extend(res)
                break
        except Exception:
            # Zaman asimi/baglanti hatasinda ikinci sorguyu bekleme
            break
    return collected


def scan_trendyol_detail(trendyol_id: str, url: str) -> tuple[list[dict], list[str]]:
    if not trendyol_id:
        return [], []
    offers, coupons = [], []
    try:
        api_url = (
            f"https://public.trendyol.com/discovery-web-productgw-service/api/productDetail/{trendyol_id}"
            "?storefrontId=1&culture=tr-TR"
        )
        resp = _http_get(api_url, timeout=12, use_tr_cookies=True)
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
            offers.append({"store": "Trendyol (Doğrudan)", "title": full_name, "price": best_p, "link": url, "verified": True})
        if selling and discounted and discounted < selling:
            coupons.append(f"Sepette indirim: {fmt_tl(selling)} -> {fmt_tl(discounted)}")
        for promo in result.get("promotions", []):
            if promo.get("name"):
                coupons.append(f"Trendyol Kampanya: {promo['name']}")
    except Exception:
        pass
    return offers, coupons


def scan_direct_fast(url: str) -> list[dict]:
    if not is_product_page_url(url):
        return []
    try:
        resp = _http_get(url, timeout=12, use_tr_cookies=True)
        if resp.status_code == 200 and not _is_country_redirect(str(resp.url)):
            return _parse_direct_page_html(resp.text, url)
    except Exception:
        pass
    return []


# ---------- 2. Katman: Playwright & Canli Fiyat Dogrulama ----------

PLAYWRIGHT_FALLBACK_KEYS = ("vatan", "teknosa", "mediamarkt", "hepsiburada", "evidea", "koctas", "n11")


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
    store_by_key = {s["key"]: s for s in RETAIL_STORES}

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

            for q in queries[:2]:
                try:
                    ak_url = f"https://www.akakce.com/arama/?q={quote_plus(q)}"
                    page.goto(ak_url, wait_until="domcontentloaded", timeout=20000)
                    page.wait_for_timeout(2200)
                    res = _parse_akakce_html(page.content(), primary_q, ref, strict_filter=strict_filter, page_url=page.url)
                    if res:
                        offers.extend(res)
                        break
                except Exception:
                    pass

            try:
                cm_url = f"https://www.cimri.com/arama?q={quote_plus(primary_q)}"
                page.goto(cm_url, wait_until="domcontentloaded", timeout=20000)
                page.wait_for_timeout(2500)
                offers.extend(_parse_cimri_html(page.content(), primary_q, ref, strict_filter=strict_filter))
            except Exception:
                pass

            for skey in PLAYWRIGHT_FALLBACK_KEYS:
                if len(offers) >= 6:
                    break
                cfg = store_by_key.get(skey)
                if not cfg:
                    continue
                try:
                    s_url = _build_store_search_url(cfg, primary_q)
                    page.goto(s_url, wait_until="domcontentloaded", timeout=20000)
                    page.wait_for_timeout(2200)
                    res = _parse_retail_store_html(page.content(), cfg, primary_q, ref, strict_filter=strict_filter, page_url=page.url)
                    if res:
                        offers.extend(res)
                except Exception:
                    pass

            direct_urls = [u for u in [prod.get("original_url", "")] + list(prod.get("extra_urls") or []) if is_product_page_url(u)]
            for u in direct_urls[:2]:
                try:
                    page.goto(u, wait_until="domcontentloaded", timeout=20000)
                    page.wait_for_timeout(2500)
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


def verify_single_offer_live(url: str, allow_browser: bool = True) -> tuple[float | None, bool]:
    if not is_product_page_url(url):
        return None, False

    try:
        resp = _http_get(url, timeout=8, use_tr_cookies=True)
        if resp.status_code == 200 and not _is_country_redirect(str(resp.url)):
            parsed = _parse_direct_page_html(resp.text, url)
            if parsed:
                return parsed[0]["price"], False
    except Exception:
        pass

    if not allow_browser:
        return None, False

    try:
        from playwright.sync_api import sync_playwright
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
            page.goto(url, wait_until="domcontentloaded", timeout=12000)
            page.wait_for_timeout(1800)
            html = page.content()
            browser.close()
            parsed = _parse_direct_page_html(html, url)
            if parsed:
                return parsed[0]["price"], False
    except Exception:
        pass

    return None, False


def sanitize_and_verify_offers(offers: list[dict], prod: dict) -> tuple[list[dict], list[dict]]:
    if not offers:
        return [], []

    sorted_offers = sorted(offers, key=lambda x: x["price"])
    prices = [o["price"] for o in sorted_offers]

    market_anchor = prod.get("reference_price")
    if len(prices) >= 2:
        upper_half = prices[len(prices) // 2:]
        upper_med = statistics.median(upper_half)
        market_anchor = max(market_anchor, upper_med) if market_anchor else upper_med

    cleaned = []
    anomalies = []
    live_checks = 0

    for o in sorted_offers:
        store_base = o["store"].split(" (")[0]
        is_aggregator = store_base in ("Akakçe", "Cimri", "Epey", "Trendyol")
        is_suspicious_low = bool(market_anchor and o["price"] < market_anchor * 0.65)

        if is_suspicious_low and not is_aggregator and live_checks < 1:
            live_checks += 1
            real_price, oos = verify_single_offer_live(o["link"], allow_browser=True)
            if oos:
                bad = dict(o)
                bad["ai_reason"] = "Stok tükendi (canlı doğrulama)"
                anomalies.append(bad)
                continue
            if real_price is not None:
                fixed = dict(o)
                fixed["price"] = real_price
                fixed["verified"] = True
                if abs(real_price - o["price"]) > 5:
                    fixed["ai_reason"] = f"Sayfadan düzeltildi (kart {fmt_tl(o['price'])} idi)"
                cleaned.append(fixed)
                continue
            else:
                bad = dict(o)
                bad["ai_reason"] = f"Doğrulanamayan aşırı düşük kart fiyatı (piyasa ~{fmt_tl(market_anchor)})"
                anomalies.append(bad)
                continue

        if not o.get("verified") and not is_aggregator and live_checks < 1:
            live_checks += 1
            real_price, oos = verify_single_offer_live(o["link"], allow_browser=False)
            if oos:
                bad = dict(o)
                bad["ai_reason"] = "Stok tükendi"
                anomalies.append(bad)
                continue
            if real_price is not None:
                fixed = dict(o)
                fixed["price"] = real_price
                fixed["verified"] = True
                cleaned.append(fixed)
                continue

        cleaned.append(o)

    cleaned.sort(key=lambda x: x["price"])
    return cleaned, anomalies


def _dedup_offers(raw_offers: list[dict]) -> list[dict]:
    unique = []
    seen_keys = set()
    for o in sorted(raw_offers, key=lambda x: x["price"]):
        key = (o["store"], round(o["price"], 2), normalize_url_for_compare(o["link"]) or o["link"])
        if key not in seen_keys:
            seen_keys.add(key)
            unique.append(o)
    return unique


def _format_top_offers_diverse(offers: list[dict], limit: int = 5) -> str:
    chosen = []
    rest = []
    seen_stores = set()
    for o in offers:
        base_s = o["store"].split(" (")[0]
        if base_s not in seen_stores:
            chosen.append(o)
            seen_stores.add(base_s)
        else:
            rest.append(o)
    final = (chosen + rest)[:limit]
    final.sort(key=lambda x: x["price"])
    return "\n".join(f"• {o['store']}: {fmt_tl(o['price'])} — {o['title'][:45]}" for o in final)


def find_best_offers(session: cffi_requests.Session, prod: dict, state: dict) -> dict:
    use_ai = bool(GEMINI_API_KEY)
    strict = not use_ai
    ref = prod.get("reference_price")
    queries = get_product_search_queries(prod)
    primary_q = queries[0] if queries else (prod.get("search_query") or "")

    raw_offers, coupons = [], []
    diag: dict[str, int] = {}

    target_ctx = f"{prod.get('canonical_name') or ''} {primary_q} {prod.get('coupon_keywords') or ''}"
    tasks = {}
    with ThreadPoolExecutor(max_workers=14) as ex:
        if queries:
            tasks[ex.submit(scan_akakce, queries, primary_q, ref, strict)] = "Akakçe"
            tasks[ex.submit(scan_cimri, queries, primary_q, ref, strict)] = "Cimri"
            tasks[ex.submit(scan_trendyol_search, queries, primary_q, ref, strict)] = "Trendyol"
            for cfg in RETAIL_STORES:
                tasks[ex.submit(scan_retail_store, cfg, queries, primary_q, ref, strict, target_ctx)] = cfg["name"]

        if prod.get("trendyol_id"):
            ty_url = prod.get("trendyol_url") or prod["original_url"]
            tasks[ex.submit(scan_trendyol_detail, prod["trendyol_id"], ty_url)] = "__ty_detail__"

        all_direct_urls = [prod.get("original_url", "")] + list(prod.get("extra_urls") or [])
        for u in all_direct_urls:
            if not is_product_page_url(u):
                continue
            if prod.get("trendyol_id") and "trendyol.com" in u.lower():
                continue
            tasks[ex.submit(scan_direct_fast, u)] = "Doğrudan Link"

        for fut in as_completed(tasks):
            label = tasks[fut]
            try:
                res = fut.result()
                if label == "__ty_detail__":
                    ty_of, ty_cp = res
                    diag["Trendyol (Link)"] = diag.get("Trendyol (Link)", 0) + len(ty_of)
                    raw_offers.extend(ty_of)
                    coupons.extend(ty_cp)
                else:
                    diag[label] = diag.get(label, 0) + len(res)
                    raw_offers.extend(res)
            except Exception:
                pass

    has_strong_fast = any(
        not is_accessory(o["title"], primary_q) and matches_model_tokens(o["title"], primary_q)
        for o in raw_offers
    )
    if not has_strong_fast:
        pw = scan_with_playwright(prod, queries, strict_filter=strict)
        diag["Tarayıcı Yedeği"] = len(pw)
        raw_offers.extend(pw)

    unique = _dedup_offers(raw_offers)

    exact, raw_alternatives, rejected = [], [], []
    used_ai = False

    if use_ai and unique:
        exact, raw_alternatives, rejected = ai_verify_offers(prod, unique, state, primary_q)
        if exact or raw_alternatives or rejected:
            used_ai = True

    if not used_ai:
        exact = [
            o for o in unique
            if not is_accessory(o["title"], primary_q)
            and matches_model_tokens(o["title"], primary_q)
            and not (ref and o["price"] < ref * 0.45)
        ]
        raw_alternatives = _rule_based_close_alternatives(unique, exact, prod, primary_q)

    # Son guvenlik katmani: batarya/aksesuarlari ele ve taksit/anomali kartlarini canli dogrula
    exact = [o for o in exact if not is_accessory(o["title"], primary_q)]
    exact, anomalies = sanitize_and_verify_offers(exact, prod)
    rejected.extend(anomalies)

    # Alt/ust model onerilerini de fiyat mantiklilik suzgecinden gecir (sadece gercekten mantikli kalanlar!)
    raw_alternatives = [o for o in raw_alternatives if not is_accessory(o["title"], primary_q)]
    smart_alternatives = filter_smart_alternatives(exact, raw_alternatives, prod)

    return {
        "exact": exact,
        "alternatives": smart_alternatives,
        "rejected": rejected,
        "coupons": coupons,
        "used_ai": used_ai,
        "diag": diag,
    }


# ---------- Kupon ve Sicak Firsat Takibi (En Fazla 2 Saatlik + AI Destekli) ----------

def _coupon_hash_keys(prod: dict, prefix: str, suffix_data: str) -> tuple[str, str]:
    uid = prod.get("uid") or str(prod["id"])
    primary = hashlib.sha256(f"{prefix}:uid:{uid}:{suffix_data}".encode()).hexdigest()
    legacy = hashlib.sha256(f"{prefix}:{prod['id']}:{suffix_data}".encode()).hexdigest()
    return primary, legacy


MAX_AI_COUPON_CHECKS_PER_RUN = 12


def parse_tg_channel_tokens(raw_text: str) -> tuple[list[str], list[str]]:
    """
    Metin icindeki Telegram kanal linklerini (https://t.me/kanal, t.me/s/kanal) veya @kanal adlarini cikarir.
    Donus: (gecerli_herkese_acik_kanallar, ozel_davet_linkleri)
    """
    channels: list[str] = []
    private_links: list[str] = []
    seen = set()

    for m in re.finditer(r"(?:https?://)?(?:t\.me|telegram\.me)/(?:s/)?([^\s/?#]+)", raw_text or "", flags=re.IGNORECASE):
        token = m.group(1).strip().rstrip(".,;)")
        if not token:
            continue
        if token.startswith("+") or token.lower() == "joinchat":
            private_links.append(m.group(0))
            continue
        low = token.lower()
        if re.fullmatch(r"[a-z0-9_]{4,64}", low) and low not in seen:
            seen.add(low)
            channels.append(low)

    if not channels and not private_links:
        for tok in re.split(r"[\s,;]+", (raw_text or "").strip()):
            tok = tok.strip().lstrip("@").lower()
            if re.fullmatch(r"[a-z0-9_]{4,64}", tok) and tok not in seen:
                seen.add(tok)
                channels.append(tok)

    return channels, private_links


def get_active_tg_channels(state: dict) -> list[str]:
    """Varsayilan + .env + kullanici tarafindan eklenen aktif Telegram kanallarini tekillestirerek dondurur."""
    disabled = {c.lower() for c in (state.get("disabled_tg_channels") or [])}
    custom = [c.lower() for c in (state.get("custom_tg_channels") or []) if c]
    ordered = custom + EXTRA_TG_CHANNELS + DEFAULT_TG_CHANNELS
    result = []
    seen = set()
    for ch in ordered:
        c = ch.strip().lstrip("@").lower()
        if not c or c in seen or c in disabled:
            continue
        seen.add(c)
        result.append(c)
    return result


def _coupon_content_hash(prod: dict, text: str) -> str:
    """Farkli kanallarda birebir ayni kupon paylasildiginda tekrar bildirim atilmasini engeller."""
    no_urls = re.sub(r"https?://\S+", " ", text or "", flags=re.IGNORECASE)
    norm = re.sub(r"[^a-z0-9ğüşöçı]", "", no_urls.lower())[:90]
    uid = prod.get("uid") or str(prod["id"])
    return hashlib.sha256(f"content:uid:{uid}:{norm}".encode()).hexdigest()


def _match_and_notify_coupon(
    state: dict,
    seen: set,
    source_name: str,
    text: str,
    link: str,
    published_utc: datetime | None,
    diag: dict,
) -> None:
    fresh, age_label = is_fresh_coupon(published_utc)
    if not fresh:
        return

    low = text.lower()
    if not any(w in low for w in ("kupon", "kod", "indirim", "tık hızı", "sepette", "fırsat", "tl", "₺", "%")):
        return

    is_general_coupon = any(g in low for g in GENERAL_COUPON_TRIGGERS)

    for prod in state["products"]:
        kws = [k.strip().lower() for k in prod.get("coupon_keywords", "").split(",") if k.strip()]
        keyword_hit = any(kw in low for kw in kws)

        if not keyword_hit and not (GEMINI_API_KEY and is_general_coupon):
            continue

        c_hash, legacy_hash = _coupon_hash_keys(prod, source_name, f"{link}:{text[:80]}")
        content_hash = _coupon_content_hash(prod, text)
        if c_hash in seen or legacy_hash in seen or content_hash in seen:
            continue

        seen.add(c_hash)
        seen.add(content_hash)
        state["seen_coupons"].append(c_hash)
        state["seen_coupons"].append(content_hash)

        ai_comment = ""
        prob_badge = ""
        if GEMINI_API_KEY:
            if diag["ai_checked"] >= MAX_AI_COUPON_CHECKS_PER_RUN and not keyword_hit:
                continue
            diag["ai_checked"] += 1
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
        diag["sent"] += 1


def _fetch_tg_channel_items(channel: str) -> tuple[str, list[dict], str | None]:
    items = []
    try:
        resp = _http_get(f"https://t.me/s/{channel}", timeout=6)
        if resp.status_code != 200:
            return channel, [], f"HTTP{resp.status_code}"
        soup = BeautifulSoup(resp.text, "html.parser")
        wraps = soup.select(".tgme_widget_message_wrap")
        if not wraps:
            return channel, [], "kapalı/yok"
        for wrap in wraps[-25:]:
            text_el = wrap.select_one(".tgme_widget_message_text")
            link_el = wrap.select_one("a.tgme_widget_message_date")
            time_el = wrap.select_one("a.tgme_widget_message_date time[datetime], time[datetime]")
            if not text_el or not time_el:
                continue
            pub_dt = parse_iso_utc(time_el.get("datetime", ""))
            msg_text = text_el.get_text(" ", strip=True)
            msg_link = link_el["href"] if link_el and link_el.get("href") else f"https://t.me/{channel}"
            items.append({"text": msg_text, "link": msg_link, "pub_dt": pub_dt})
        if not items:
            return channel, [], "boş"
        return channel, items, None
    except Exception as e:
        return channel, [], type(e).__name__


def _fetch_rss_feed_items(feed_url: str) -> tuple[str, list[dict], str | None]:
    source = urlparse(feed_url).netloc.replace("www.", "")
    items = []
    try:
        resp = _http_get(feed_url, timeout=7)
        if resp.status_code != 200:
            return source, [], f"{source}:HTTP{resp.status_code}"
        parsed = feedparser.parse(resp.text)
        for entry in parsed.entries[:20]:
            pub_dt = parse_feed_entry_utc(entry)
            title = entry.get("title", "")
            summary = entry.get("summary", "")
            link = entry.get("link", feed_url)
            items.append({"text": f"{title} {summary}", "link": link, "pub_dt": pub_dt})
        if not items:
            return source, [], f"{source}:boş/engel"
        return source, items, None
    except Exception as e:
        return source, [], f"{source}:{type(e).__name__}"


def format_coupon_diag_line(diag: dict | None) -> str:
    if not diag:
        return "Henüz taranmadı"
    hot_cnt = diag.get("tg_hot_channels", 0)
    ok_tg = diag.get("tg_ok_channels", 0)
    base = (
        f"Telegram={diag.get('tg_fresh', 0)} taze ({ok_tg} aktif kanal, {hot_cnt} tanesi 10+/gün) | "
        f"Forum={diag.get('rss_fresh', 0)} taze ({diag.get('rss_read', 0)} okundu)"
    )
    errs = diag.get("err") or []
    if errs:
        base += f" | Erişilemeyen: {len(errs)} kaynak"
    return base


def check_all_coupon_sources(session: cffi_requests.Session, state: dict) -> dict:
    now_utc = datetime.now(timezone.utc)
    channels = get_active_tg_channels(state)
    custom_set = {c.lower() for c in (state.get("custom_tg_channels") or [])}
    ch_stats = state.setdefault("tg_channel_stats", {})
    disabled = state.setdefault("disabled_tg_channels", [])

    diag = {
        "tg_checked": len(channels),
        "tg_ok_channels": 0,
        "tg_hot_channels": 0,
        "tg_read": 0,
        "tg_fresh": 0,
        "rss_read": 0,
        "rss_fresh": 0,
        "ok": [],
        "err": [],
        "auto_disabled": [],
        "ai_checked": 0,
        "sent": 0,
        "checked_at": now_utc.isoformat(),
    }

    seen = set(state.get("seen_coupons", []))
    tg_results = []
    rss_results = []

    with ThreadPoolExecutor(max_workers=12) as ex:
        futs = {}
        for ch in channels:
            futs[ex.submit(_fetch_tg_channel_items, ch)] = "tg"
        for fu in DEFAULT_RSS_FEEDS + EXTRA_FEEDS:
            futs[ex.submit(_fetch_rss_feed_items, fu)] = "rss"
        for fut in as_completed(futs):
            kind = futs[fut]
            try:
                res = fut.result()
                if kind == "tg":
                    tg_results.append(res)
                else:
                    rss_results.append(res)
            except Exception:
                pass

    has_products = bool(state.get("products"))

    for ch, items, err in tg_results:
        prev = ch_stats.get(ch) or {}
        if err:
            diag["err"].append(f"@{ch}:{err}")
            fail_streak = int(prev.get("fail_streak", 0)) + 1
            ch_stats[ch] = {
                "posts_24h": 0,
                "fresh_2h": 0,
                "read": 0,
                "fail_streak": fail_streak,
                "status": "dead",
                "error": err,
                "checked_at": now_utc.isoformat(),
            }
            if ch not in custom_set and fail_streak >= 2 and err in ("kapalı/yok", "HTTP404", "boş"):
                if ch not in disabled:
                    disabled.append(ch)
                    diag["auto_disabled"].append(f"@{ch}")
            continue

        posts_24h = 0
        fresh_2h = 0
        for it in items:
            pub = it["pub_dt"]
            if pub is not None:
                age = (now_utc - pub).total_seconds()
                if -300 <= age <= 86400:
                    posts_24h += 1
            fresh, _ = is_fresh_coupon(pub, now_utc)
            if fresh:
                fresh_2h += 1
                diag["tg_fresh"] += 1
                if has_products:
                    _match_and_notify_coupon(state, seen, f"@{ch}", it["text"], it["link"], pub, diag)

        status = "hot" if posts_24h >= MIN_DAILY_CHANNEL_POSTS else ("low" if posts_24h > 0 else "idle")
        ch_stats[ch] = {
            "posts_24h": posts_24h,
            "fresh_2h": fresh_2h,
            "read": len(items),
            "capped": len(items) >= 20 and posts_24h >= len(items),
            "fail_streak": 0,
            "status": status,
            "error": "",
            "checked_at": now_utc.isoformat(),
        }
        diag["ok"].append(f"@{ch}")
        diag["tg_ok_channels"] += 1
        diag["tg_read"] += len(items)
        if posts_24h >= MIN_DAILY_CHANNEL_POSTS:
            diag["tg_hot_channels"] += 1

    for src_name, items, err in rss_results:
        if err:
            diag["err"].append(err)
            continue
        diag["ok"].append(src_name)
        diag["rss_read"] += len(items)
        for it in items:
            fresh, _ = is_fresh_coupon(it["pub_dt"], now_utc)
            if fresh:
                diag["rss_fresh"] += 1
                if has_products:
                    _match_and_notify_coupon(state, seen, src_name, it["text"], it["link"], it["pub_dt"], diag)

    state["last_coupon_diag"] = diag
    return diag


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


def process_telegram_inbox(session: cffi_requests.Session, state: dict) -> tuple[bool, bool, bool]:
    offset = state.get("last_update_id", 0) + 1
    data = tg_call("getUpdates", {"offset": offset, "timeout": 1})
    requested_list = False
    requested_coupons = False
    requested_channels = False

    for upd in data.get("result", []):
        state["last_update_id"] = max(state.get("last_update_id", 0), upd["update_id"])
        msg = upd.get("message") or {}
        if (msg.get("chat") or {}).get("id") != ALLOWED_CHAT_ID:
            continue
        text = (msg.get("text") or "").strip()
        if not text:
            continue

        if text.startswith(("/start", "/yardim")):
            ai_status = "AÇIK (Otomatik Gemini Model Keşfi)" if GEMINI_API_KEY else "KAPALI (GEMINI_API_KEY eklenmemiş)"
            send_tg(
                f"Fiyat ve Kupon Takip Botu Aktif ({TOTAL_STORE_COUNT} Kaynak)\n"
                f"Yapay Zeka Denetimi: {ai_status}\n"
                f"Kupon/Fırsat Tazelik Sınırı: Son {MAX_COUPON_AGE_HOURS:g} saat\n\n"
                "• Link at (sonuna hedef fiyat yazabilirsin): https://... 15000\n"
                "• /ekle Philips XC8156/10 — Link olmadan doğrudan model adıyla takip et\n"
                "• /liste — Güncel taramayı yapıp takip listesini göster\n"
                "• /analiz 1 — AI ile 19 mağaza + mantıklı 1 alt/üst model önerilerini raporla\n"
                "• /hedef 1 14500 — Hedef fiyat belirle\n"
                "• /sorgu 1 Philips XC8156/10 — Arama adını düzelt ve yeniden tara\n"
                "• /kupon 1 philips, 8156, süpürge — Kupon kelimelerini ayarla\n"
                "• /kuponlar — Kupon kaynaklarının son 2 saatlik canlı durumunu göster\n"
                "• /kanallar — Takip edilen Telegram fırsat kanallarını (24s paylaşım sayısıyla) listele\n"
                "• /kanalekle https://t.me/kanal — Yeni Telegram fırsat kanalı ekle (doğrudan t.me linki de atabilirsin)\n"
                "• /kanalsil kanal_adi — Kanalı çıkar | /kanaltemizle — Günde 10 altı paylaşanları temizle\n"
                "• /sifirla 1 (veya /sifirla hepsi) — Fiyat geçmişini sıfırla\n"
                "• /sil 1 2 — Ürünü sil (kalanlar otomatik 1, 2, 3... diye yeniden sıralanır)"
            )
        elif text.startswith("/liste"):
            requested_list = True
        elif text.startswith("/sifirla"):
            parts = text.split()
            if len(parts) >= 2 and parts[1].lower() in ("hepsi", "all"):
                for p in state["products"]:
                    p["last_price"] = None
                    p["lowest_price"] = None
                    p["reference_price"] = None
                    p["last_store"] = None
                send_tg("Tüm ürünlerin fiyat geçmişi sıfırlandı; güncel fiyatlar yeniden taranıyor.")
            elif len(parts) >= 2 and parts[1].isdigit():
                pid = int(parts[1])
                for p in state["products"]:
                    if p["id"] == pid:
                        p["last_price"] = None
                        p["lowest_price"] = None
                        p["reference_price"] = None
                        p["last_store"] = None
                        send_tg(f"#{pid} fiyat geçmişi sıfırlandı; yeniden taranıyor.")
                        break
            else:
                send_tg("Kullanım: /sifirla 1 veya /sifirla hepsi")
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
                            f"{TOTAL_STORE_COUNT} kaynakta AI doğrulamasıyla yeniden taranıyor..."
                        )
                        break
            else:
                send_tg("Kullanım: /sorgu 1 Philips XC8156/10")
        elif text.startswith("/kuponlar"):
            requested_coupons = True
        elif text.startswith("/kanallar"):
            requested_channels = True
        elif text.startswith("/kanalekle"):
            body = text.split(maxsplit=1)[1] if len(text.split(maxsplit=1)) > 1 else ""
            new_chs, privs = parse_tg_channel_tokens(body)
            if not new_chs and not privs:
                send_tg("Kullanım: /kanalekle https://t.me/indirimin_kralicelerii (birden fazla link atabilirsin)")
            else:
                custom = state.setdefault("custom_tg_channels", [])
                disabled = state.setdefault("disabled_tg_channels", [])
                added = []
                for ch in new_chs:
                    if ch in disabled:
                        disabled.remove(ch)
                    if ch not in custom:
                        custom.append(ch)
                        added.append(f"@{ch}")
                msg_parts = []
                if added:
                    msg_parts.append("Kupon kanallarına eklendi: " + ", ".join(added))
                    requested_channels = True
                elif new_chs:
                    msg_parts.append("Bu kanallar zaten takip listesinde.")
                if privs:
                    msg_parts.append("Not: Özel davet linkleri (t.me/+...) web önizlemesine kapalı olduğu için eklenemez; sadece herkese açık t.me/kullanici_adi kanalları desteklenir.")
                send_tg("\n".join(msg_parts))
        elif text.startswith("/kanalsil"):
            body = text.split(maxsplit=1)[1] if len(text.split(maxsplit=1)) > 1 else ""
            rem_chs, _ = parse_tg_channel_tokens(body)
            if not rem_chs:
                send_tg("Kullanım: /kanalsil kanal_adi")
            else:
                custom = state.setdefault("custom_tg_channels", [])
                disabled = state.setdefault("disabled_tg_channels", [])
                removed = []
                for ch in rem_chs:
                    if ch in custom:
                        custom.remove(ch)
                    if ch not in disabled:
                        disabled.append(ch)
                    removed.append(f"@{ch}")
                send_tg("Kupon kanallarından çıkarıldı: " + ", ".join(removed))
        elif text.startswith("/kanaltemizle"):
            stats = state.get("tg_channel_stats") or {}
            disabled = state.setdefault("disabled_tg_channels", [])
            custom = state.setdefault("custom_tg_channels", [])
            active = get_active_tg_channels(state)
            removed = []
            for ch in active:
                st = stats.get(ch)
                if not st:
                    continue
                if st.get("status") == "dead" or int(st.get("posts_24h", 0)) < MIN_DAILY_CHANNEL_POSTS:
                    if ch not in disabled:
                        disabled.append(ch)
                    if ch in custom:
                        custom.remove(ch)
                    removed.append(f"@{ch} ({st.get('posts_24h', 0)}/24s)")
            if removed:
                send_tg(
                    f"Son 24 saatte {MIN_DAILY_CHANNEL_POSTS} altı paylaşım yapan veya kapalı {len(removed)} kanal temizlendi:\n"
                    + ", ".join(removed[:20])
                )
                requested_channels = True
            else:
                send_tg(f"Temizlenecek düşük aktiflikte kanal bulunamadı (tümü {MIN_DAILY_CHANNEL_POSTS}+/24s veya henüz ölçülmedi).")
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
            # Kullanici dogrudan t.me/<kanal> linki attiysa urun degil kupon kanali olarak ekle!
            if re.search(r"(?:https?://)?(?:t\.me|telegram\.me)/", text, flags=re.IGNORECASE) and not re.search(
                r"(?:trendyol|hepsiburada|n11|amazon|akakce|cimri|vatan|mediamarkt|teknosa|evidea|koctas|ty\.gl)",
                text,
                flags=re.IGNORECASE,
            ):
                new_chs, privs = parse_tg_channel_tokens(text)
                if new_chs or privs:
                    custom = state.setdefault("custom_tg_channels", [])
                    disabled = state.setdefault("disabled_tg_channels", [])
                    added = []
                    for ch in new_chs:
                        if ch in disabled:
                            disabled.remove(ch)
                        if ch not in custom:
                            custom.append(ch)
                            added.append(f"@{ch}")
                    msg_parts = []
                    if added:
                        msg_parts.append("Telegram fırsat kanalı olarak eklendi: " + ", ".join(added))
                        requested_channels = True
                    elif new_chs:
                        msg_parts.append("Bu Telegram kanalı zaten kupon takibinde.")
                    if privs:
                        msg_parts.append("Not: Özel davet linkleri (t.me/+...) okunamaz; sadece herkese açık t.me/kullanici_adi kanalları desteklenir.")
                    send_tg("\n".join(msg_parts))
                    continue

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

    dedup_notes = deduplicate_existing_products(state)
    reindex_changes = reindex_products(state)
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

    return requested_list, requested_coupons, requested_channels


# ---------- Ana Tarama Dongusu ----------

def _send_analysis_report(p: dict, scan_res: dict, coupon_diag: dict | None = None) -> None:
    exact = scan_res["exact"]
    alts = scan_res["alternatives"]
    rejected = scan_res["rejected"]
    diag = scan_res.get("diag") or {}
    name = p.get("canonical_name") or p["search_query"]
    sq_list = get_product_search_queries(p)

    hit_stores = [f"{k}={v}" for k, v in sorted(diag.items()) if v > 0]
    diag_line = ", ".join(hit_stores) if hit_stores else "hiçbir kaynaktan ham ilan dönmedi"

    lines = [
        f"AI ÜRÜN ANALİZ RAPORU (#{p['id']})",
        f"Hedef Ürün: {name}",
        f"AI Durumu: {LAST_AI_STATUS}",
        f"Kullanılan Kısa Aramalar: {' | '.join(sq_list[:4])}",
        f"Taranan Kaynak: {TOTAL_STORE_COUNT} mağaza | Sonuç verenler: {diag_line}",
        f"Kupon Taraması (son {MAX_COUPON_AGE_HOURS:g} sa): {format_coupon_diag_line(coupon_diag)}",
    ]
    if p.get("must_have"):
        lines.append(f"Zorunlu Kriterler: {', '.join(p['must_have'])}")

    if exact:
        lines.append("\nOnaylanan Birebir İlanlar:")
        for o in exact[:6]:
            r = f" [{o['ai_reason']}]" if o.get("ai_reason") else ""
            lines.append(f"• {o['store']}: {fmt_tl(o['price'])} — {o['title'][:45]}{r}")
    else:
        lines.append("\nOnaylanan Birebir İlan: Bulunamadı")

    if alts:
        lines.append("\nMantıklı Alt / Üst Model Önerileri:")
        for a in alts[:3]:
            badge = a.get("alt_badge") or "Yakın Model"
            r = f" — {a['ai_reason']}" if a.get("ai_reason") else ""
            lines.append(
                f"• [{badge}] {a['store']}: {fmt_tl(a['price'])}\n"
                f"  {a['title'][:55]}{r}\n"
                f"  Link: {a['link']}"
            )

    if rejected:
        lines.append(f"\nElenen / Anomali İlanlar ({len(rejected)} adet):")
        for rej in rejected[:4]:
            r = f" ({rej['ai_reason']})" if rej.get("ai_reason") else ""
            lines.append(f"• {fmt_tl(rej['price'])} — {rej['title'][:40]}{r}")

    if exact:
        comment = ai_evaluate_deal(p, exact[0], ["Manuel analiz"], alts)
        if comment:
            lines.append(f"\nAI Değerlendirmesi:\n{comment}")
        lines.append(f"\nEn ucuz birebir link: {exact[0]['link']}")

    send_tg("\n".join(lines))


def _notify_hot_alternatives(p: dict, exact: list[dict], alternatives: list[dict], state: dict) -> None:
    """Fiyati hedef urune gore gercekten cok mantikli bir alt/ust model firsati yakalanirsa ayri oneri mesaji atar."""
    if not exact or not alternatives:
        return
    seen_alts = set(state.setdefault("seen_alt_deals", []))
    exact_best = exact[0]["price"]

    for a in alternatives:
        if not a.get("is_hot_alt"):
            continue
        # Fiyat 250 TL kova bazinda tekillestirilir (ayni firsat her 10 dk'da tekrar mesaj atmasin)
        price_bucket = int(a["price"] // 250) * 250
        key_raw = f"alt:{p.get('uid') or p['id']}:{a['store']}:{a['title'][:40].lower()}:{price_bucket}"
        alt_hash = hashlib.sha256(key_raw.encode()).hexdigest()
        if alt_hash in seen_alts:
            continue
        seen_alts.add(alt_hash)
        state["seen_alt_deals"].append(alt_hash)

        send_tg(
            f"ALT / ÜST MODEL FIRSATI ÖNERİSİ (#{p['id']})\n"
            f"Takip edilen: {p.get('canonical_name') or p['search_query']} (En ucuz: {fmt_tl(exact_best)})\n\n"
            f"Öneri: {a.get('alt_badge', 'Yakın Model')}\n"
            f"Fiyat: {fmt_tl(a['price'])} ({a['store']})\n"
            f"İlan: {a['title'][:75]}\n"
            f"Not: {a.get('ai_reason') or 'Fiyat avantajı nedeniyle değerlendirilebilir.'}\n"
            f"Link: {a['link']}"
        )
        break


def run_scans(session: cffi_requests.Session, state: dict) -> dict:
    seen = set(state.get("seen_coupons", []))
    pending_analyses: list[tuple[dict, dict]] = []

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
            pending_analyses.append((p, scan_res))

        if not offers:
            p["fail_count"] = p.get("fail_count", 0) + 1
            if p.pop("just_added", False):
                name_hint = p.get("canonical_name") or p["search_query"] or "(kısa linkten ürün adı okunamadı)"
                alt_block = ""
                if alternatives:
                    alt_lines = "\n".join(
                        f"• [{a.get('alt_badge', 'Yakın')}] {a['store']}: {fmt_tl(a['price'])} — {a['title'][:45]}"
                        for a in alternatives[:3]
                    )
                    alt_block = f"\n\nMantıklı yakın ihtimaller:\n{alt_lines}"
                send_tg(
                    f"Ürün #{p['id']} eklendi ancak {TOTAL_STORE_COUNT} kaynakta '{name_hint}' için birebir eşleşen ilan onaylanamadı.\n"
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
            top_lines = _format_top_offers_diverse(offers, limit=5)
            ai_tag = " [AI Onaylı]" if scan_res["used_ai"] else ""
            extra_notes = []
            if p.get("ai_confidence") == "low":
                extra_notes.append(f"AI Uyarısı: Linkten üründen tam emin olamadım; yanlışsa `/sorgu {p['id']} Marka Model` ile düzelt.")
            if rejected:
                extra_notes.append(f"Kontrol: {len(rejected)} uyumsuz/aksesuar/anomali ilanı elendi.")
            if alternatives:
                alt0 = alternatives[0]
                extra_notes.append(
                    f"Mantıklı alternatif [{alt0.get('alt_badge', 'Yakın')}]: {fmt_tl(alt0['price'])} ({alt0['title'][:42]})"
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
                f"Onaylanan en iyi fiyatlar ({TOTAL_STORE_COUNT} kaynak tarandı):\n{top_lines}"
                f"{notes_block}\n\n"
                f"En ucuz link: {best['link']}\n"
                f"(Detaylı kontrol için /analiz {p['id']})"
            )
        elif is_merged:
            top_lines = _format_top_offers_diverse(offers, limit=5)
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

            if not force_analysis:
                _notify_hot_alternatives(p, offers, alternatives, state)

        for c_text in coupons:
            c_hash, legacy_hash = _coupon_hash_keys(p, "ty", c_text)
            if c_hash not in seen and legacy_hash not in seen:
                seen.add(c_hash)
                state["seen_coupons"].append(c_hash)
                send_tg(
                    f"MAĞAZA KUPONU (#{p['id']} - {p.get('canonical_name') or p['search_query']})\n"
                    f"{c_text}\nLink: {p.get('trendyol_url') or p['original_url']}"
                )

    coupon_diag = check_all_coupon_sources(session, state)

    for prod_item, res_item in pending_analyses:
        _send_analysis_report(prod_item, res_item, coupon_diag)

    return coupon_diag


def _format_ch_stat_line(ch: str, st: dict) -> str:
    p24 = st.get("posts_24h", 0)
    f2 = st.get("fresh_2h", 0)
    plus = "+" if st.get("capped") else ""
    return f"• @{ch} — 24s: {p24}{plus} gönderi | son {MAX_COUPON_AGE_HOURS:g}s: {f2} taze"


def _send_channels_report(state: dict) -> None:
    active = get_active_tg_channels(state)
    stats = state.get("tg_channel_stats") or {}
    disabled = state.get("disabled_tg_channels") or []

    hot, low, dead = [], [], []
    for ch in active:
        st = stats.get(ch)
        if not st:
            low.append((0, ch, {"posts_24h": 0, "fresh_2h": 0}))
        elif st.get("status") == "dead":
            dead.append((ch, st.get("error", "hata")))
        elif int(st.get("posts_24h", 0)) >= MIN_DAILY_CHANNEL_POSTS:
            hot.append((int(st.get("posts_24h", 0)), ch, st))
        else:
            low.append((int(st.get("posts_24h", 0)), ch, st))

    hot.sort(key=lambda x: x[0], reverse=True)
    low.sort(key=lambda x: x[0], reverse=True)

    lines = [
        f"TELEGRAM FIRSAT KANALLARI ({len(active)} aktif)",
        f"Yüksek aktiflik eşiği: Son 24 saatte {MIN_DAILY_CHANNEL_POSTS}+ gönderi",
    ]
    if hot:
        lines.append(f"\nÇok Aktif Kanallar ({len(hot)} adet):")
        for _, ch, st in hot[:18]:
            lines.append(_format_ch_stat_line(ch, st))
    else:
        lines.append("\nÇok Aktif Kanal (10+/24s): Henüz tespit edilmedi.")

    if low:
        lines.append(f"\nDaha Az Aktif Kanallar ({len(low)} adet):")
        for _, ch, st in low[:10]:
            lines.append(_format_ch_stat_line(ch, st))

    if dead:
        lines.append(f"\nErişilemeyen / Kapalı ({len(dead)} adet):")
        lines.append(", ".join(f"@{ch} ({err})" for ch, err in dead[:10]))

    if disabled:
        lines.append(f"\nOtomatik/elle pasife alınan: {len(disabled)} kanal")

    lines.append("\nYeni kanal eklemek için doğrudan https://t.me/... linkini yapıştır veya /kanaltemizle ile az aktifleri çıkar.")
    send_tg("\n".join(lines))


def _send_coupon_status_report(diag: dict | None, state: dict) -> None:
    if not diag:
        send_tg("Kupon taraması henüz çalışmadı.")
        return

    stats = state.get("tg_channel_stats") or {}
    active = get_active_tg_channels(state)
    ranked = sorted(
        [(int((stats.get(ch) or {}).get("posts_24h", 0)), ch, stats.get(ch) or {}) for ch in active if (stats.get(ch) or {}).get("status") != "dead"],
        key=lambda x: x[0],
        reverse=True,
    )
    top_lines = "\n".join(_format_ch_stat_line(ch, st) for _, ch, st in ranked[:8]) or "—"
    err_list = ", ".join((diag.get("err") or [])[:6]) or "Yok"
    auto_dis = diag.get("auto_disabled") or []
    dis_note = f"\n• Otomatik pasife alınan kapalı kanallar: {', '.join(auto_dis)}" if auto_dis else ""

    send_tg(
        f"KUPON & FIRSAT MOTORU DURUMU (Son {MAX_COUPON_AGE_HOURS:g} Saat)\n"
        f"• Telegram kanalları: {diag.get('tg_ok_channels', 0)}/{diag.get('tg_checked', 0)} erişildi | "
        f"{diag.get('tg_hot_channels', 0)} kanal 10+/gün aktif\n"
        f"• Taze Telegram paylaşımı: {diag.get('tg_fresh', 0)} ({diag.get('tg_read', 0)} mesaj okundu)\n"
        f"• Forum RSS akışları: {diag.get('rss_fresh', 0)} taze konu ({diag.get('rss_read', 0)} konu okundu)\n"
        f"• Bu turda gönderilen bildirim: {diag.get('sent', 0)}{dis_note}\n\n"
        f"En aktif kanallar:\n{top_lines}\n\n"
        f"Erişim hatası olanlar: {err_list}\n"
        "(Tam kanal listesi için /kanallar, düşük aktifleri temizlemek için /kanaltemizle)"
    )


def main() -> None:
    state = load_state()
    with cffi_requests.Session(impersonate="chrome") as session:
        requested_list, requested_coupons, requested_channels = process_telegram_inbox(session, state)
        coupon_diag = run_scans(session, state)
        if requested_channels:
            _send_channels_report(state)
        if requested_coupons:
            _send_coupon_status_report(coupon_diag, state)
        if requested_list:
            _send_product_list(state)
    save_state(state)


if __name__ == "__main__":
    main()
