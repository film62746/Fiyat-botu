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
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL_OVERRIDE = os.getenv("GEMINI_MODEL", "").strip()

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

NEGATIVE_KEYWORDS = {
    "filtre", "hepa", "başlık", "baslik", "batarya", "pil", "şarj", "sarj",
    "adaptör", "adaptor", "fırça", "firca", "boru", "hortum", "yedek",
    "uyumlu", "kılıf", "kilif", "askı", "aski", "stand", "torba", "bez", "mop ped",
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

COUPON_STOPWORDS = {
    "serisi", "seri", "kablosuz", "kadar", "kullanım", "kullanim", "emiş",
    "emis", "özel", "ozel", "indirimli", "fiyata", "satın", "satin", "alın",
    "alin", "ürününü", "urununu", "trendyol", "hepsiburada", "yeni", "büyük",
    "buyuk", "küçük", "kucuk", "başlık", "baslik", "led", "aqua", "plus",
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


def extract_model_codes(text: str) -> list[str]:
    if not text:
        return []

    found = []
    seen = set()

    patterns = [
        r"(?<![A-Za-z0-9])([A-Za-z]{1,4}\d{3,6}(?:[/-][A-Za-z0-9]{1,4})?)(?![A-Za-z0-9])",
        r"(?<![A-Za-z0-9])([A-Za-z]{2,4}-[A-Za-z0-9]*\d{2,}[A-Za-z0-9]*)(?![A-Za-z0-9])",
        r"(?<![A-Za-z0-9])(\d{3,5}[A-Za-z]{1,3}(?:[/-][A-Za-z0-9]{1,4})?)(?![A-Za-z0-9])",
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
            if re.fullmatch(r"\d{5,6}", tok):
                next_w = tokens[idx + 1].lower() if idx + 1 < len(tokens) else ""
                if next_w in NUMERIC_STOP_NEXT_WORDS:
                    continue
                if tok not in seen:
                    seen.add(tok)
                    found.append(tok)

    return found


def matches_brand(title: str, query: str) -> bool:
    words = [w.lower() for w in re.findall(r"[a-zA-ZğüşöçıİĞÜŞÖÇ]+", query) if len(w) >= 3]
    if not words:
        return True
    return words[0] in title.lower()


def matches_model_tokens(title: str, query: str) -> bool:
    title_low = title.lower()
    compact = re.sub(r"[^a-z0-9]", "", title_low)

    if not matches_brand(title, query):
        return False

    model_codes = extract_model_codes(query)
    if model_codes:
        for code in model_codes:
            parts = re.split(r"[/-]", code.lower())
            base = re.sub(r"[^a-z0-9]", "", parts[0])
            suffix = re.sub(r"[^a-z0-9]", "", parts[1]) if len(parts) > 1 else ""

            if base and base not in compact:
                return False

            if base and suffix:
                m_var = re.search(rf"{re.escape(base)}[/\-\s]?(\d{{1,3}})\b", title_low)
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


def build_smart_query(title: str, extra_text: str = "") -> tuple[str, str]:
    cleaned_title = clean_product_title(title)
    cleaned_extra = clean_product_title(extra_text)
    combined = f"{cleaned_title} {cleaned_extra}".strip()

    if not combined:
        return "", ""

    brand_words = [w for w in cleaned_title.split() if re.search(r"[A-Za-zğüşöçıİĞÜŞÖÇ]{2,}", w)]
    if not brand_words:
        brand_words = [w for w in cleaned_extra.split() if re.search(r"[A-Za-zğüşöçıİĞÜŞÖÇ]{2,}", w)]
    brand = brand_words[0] if brand_words else ""

    model_codes = extract_model_codes(cleaned_title) or extract_model_codes(cleaned_extra)

    if model_codes and brand:
        primary_code = model_codes[0]
        query = f"{brand} {primary_code}" if primary_code.lower() != brand.lower() else primary_code
    else:
        tokens = (cleaned_title or cleaned_extra).split()
        query = " ".join(tokens[:10]) if len(tokens) >= 2 else (cleaned_title or cleaned_extra)

    kw_list = []
    if brand:
        kw_list.append(brand.lower())
    if model_codes:
        base_code = re.split(r"[/-]", model_codes[0])[0].lower()
        if base_code and base_code not in kw_list:
            kw_list.append(base_code)
    for tok in (cleaned_title or cleaned_extra).split():
        t_low = tok.lower()
        if (
            len(t_low) >= 4
            and t_low not in COUPON_STOPWORDS
            and t_low not in kw_list
            and re.fullmatch(r"[a-zğüşöçı]+", t_low)
        ):
            kw_list.append(t_low)
        if len(kw_list) >= 4:
            break

    return query.strip(), ", ".join(kw_list)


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
    """
    Gemini REST API'ye ekstra kutuphane kurmadan dogrudan baglanir.
    GEMINI_API_KEY yoksa veya hata olursa None doner; bot kural tabanli calismaya devam eder.
    """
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
    """Link ve basliktan kesin urun kimligini, arama sorgusunu ve eleme kriterlerini cikarir."""
    if not GEMINI_API_KEY:
        return None
    if not any((title, description, user_text)):
        return None

    prompt = (
        "Sen bir Türkiye e-ticaret fiyat takip uzmanısın. Aşağıdaki ürün bilgilerinden kullanıcının "
        "takip etmek istediği TAM ürünü çıkar ve sadece geçerli JSON döndür.\n\n"
        f"URL: {url}\n"
        f"Başlık: {title}\n"
        f"Açıklama: {description}\n"
        f"Kullanıcı mesajı: {user_text}\n\n"
        "Kurallar:\n"
        "1. Ürün kodunu (örn. XC8156/10, 1711H, 11142) veya ayırt edici set bilgisini (örn. 12 Parça, 256 GB) asla kaybetme.\n"
        "2. search_query: Akakçe ve Trendyol'da en doğru sonucu verecek kısa ve net sorgu olsun. "
        "Model kodu varsa 'Marka ModelKodu' (örn. 'Philips XC8156/10'), yoksa 'Marka Seri KritikÖzellik' (örn. 'Tefal Ingenio UnlimitedOne 12 Parça').\n"
        "3. canonical_name: Kullanıcının Telegram'da göreceği anlaşılır tam ürün adı.\n"
        "4. must_have: Eşleşen ilanda mutlaka olması gereken kritik belirteçler listesi (maks 3 öğe).\n"
        "5. avoid: Karışabilecek yanlış modeller, farklı parça sayıları veya aksesuarlar (maks 4 öğe).\n"
        "6. coupon_keywords: Kupon taraması için 4-6 adet Türkçe küçük harfli kelime (marka, model kodu, kategori; virgülle ayrılmış).\n"
        "7. confidence: 'high', 'medium' veya 'low' (ürün adı hiç anlaşılmıyorsa 'low').\n"
        "8. note: 1 kısa Türkçe doğrulama cümlesi.\n\n"
        'JSON şeması: {"canonical_name": "", "search_query": "", "must_have": [], "avoid": [], '
        '"coupon_keywords": "", "confidence": "high", "note": ""}'
    )
    res = call_gemini_json(prompt, temperature=0.0)
    if not res or not res.get("search_query"):
        return None
    if is_gibberish_query(str(res.get("search_query", ""))):
        return None
    return res


def _offer_cache_key(prod: dict, offer: dict) -> str:
    sig = f"{prod.get('canonical_name') or prod.get('search_query')}|{prod.get('must_have')}|{offer['store']}|{offer['title']}"
    return hashlib.sha256(sig.lower().encode()).hexdigest()[:24]


def ai_verify_offers(prod: dict, candidates: list[dict], state: dict) -> tuple[list[dict], list[dict], list[dict]]:
    """
    Aday ilanlari AI ile dogrular.
    Donus: (onayli_exact_ilanlar, alternatif_ihtimaller, elenen_ilanlar)
    Ayni ilan basliklarini tekrar tekrar AI'a sormamak icin state['ai_offer_cache'] kullanir.
    """
    if not GEMINI_API_KEY or not candidates:
        return [], [], []

    cache = state.setdefault("ai_offer_cache", {})
    to_check = []
    cached_results = {}

    # En ucuz 12 adayi degerlendir (kota ve hiz icin ideal)
    pool = candidates[:12]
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
            f"ARAMA SORGUSU: {prod.get('search_query')}\n"
            f"OLMASI GEREKENLER: {json.dumps(must_have, ensure_ascii=False)}\n"
            f"ELENMESİ GEREKENLER: {json.dumps(avoid, ensure_ascii=False)}\n"
            f"REFERANS FİYAT: {fmt_tl(ref_price)}\n\n"
            f"ADAY İLANLAR:\n{json.dumps(items_payload, ensure_ascii=False)}\n\n"
            "Her aday ilan için karar ver:\n"
            "- 'exact': Hedef ürünle birebir aynı model/set/parça sayısı ve sıfır ürün.\n"
            "- 'alternative': Yakın alt/üst model, farklı renk/set veya model kodu başlıkta belirsiz olan ama değerlendirilebilecek ihtimal.\n"
            "- 'reject': Farklı model kodu (örn. XC8156 yerine XC8057), eksik parça, sadece aksesuar/filtre/yedek parça, teşhir/ikinci el veya tamamen başka ürün.\n\n"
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
    """Fiyat alarmi veya /analiz sirasinda 1-2 cumlelik kisa ihtimal/firsat degerlendirmesi uretir."""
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
    """
    Kupon/firsat mesajinin gercekten bu urunde kullanilip kullanilamayacagini degerlendirir.
    Alakasiz marka eslesmelerini (orn. Philips ampul) eler; genel platform kuponlarini yorumlar.
    """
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

    # Trendyol API'den baslik yedeği al (ozellikle preview bossa)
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

    # 1) Önce Yapay Zeka ile tam kimlik analizi dene
    ai_info = ai_parse_product(best_raw_title, preview_desc, final_url, fallback_text)
    if ai_info:
        return {
            "final_url": final_url,
            "canonical_name": ai_info.get("canonical_name") or ai_info["search_query"],
            "search_query": ai_info["search_query"],
            "trendyol_id": trendyol_id,
            "keywords": ai_info.get("coupon_keywords") or build_smart_query(ai_info["search_query"])[1],
            "must_have": ai_info.get("must_have") or [],
            "avoid": ai_info.get("avoid") or [],
            "ai_confidence": ai_info.get("confidence", "high"),
            "ai_note": ai_info.get("note", ""),
        }

    # 2) AI kapaliysa/yanit vermediyse kural tabanli yedek
    query, keywords = "", ""
    if best_raw_title and not is_gibberish_query(best_raw_title):
        query, keywords = build_smart_query(best_raw_title, f"{preview_desc} {fallback_text}")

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
            query, keywords = build_smart_query(cleaned_slug, fallback_text)

    if not query and fallback_text and not is_gibberish_query(fallback_text):
        query, keywords = build_smart_query(fallback_text)

    return {
        "final_url": final_url,
        "canonical_name": best_raw_title or query,
        "search_query": query,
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
        if strict_filter:
            if is_accessory(title, query) or not matches_model_tokens(title, query):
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


def _build_search_variants(query: str) -> list[str]:
    variants = []
    if not query:
        return variants

    def add(v: str):
        v = re.sub(r"\s+", " ", v).strip()
        if v and v not in variants:
            variants.append(v)

    add(query)
    if "/" in query:
        add(query.replace("/", " "))
        add(re.sub(r"/\w+", "", query))

    words = query.split()
    if len(words) > 5:
        short_q = " ".join(words[:5])
        m_piece = re.search(r"\b(\d+\s*parça)\b", query, flags=re.IGNORECASE)
        if m_piece and m_piece.group(1).lower() not in short_q.lower():
            short_q = f"{short_q} {m_piece.group(1)}"
        add(short_q)

    return variants


# ---------- 1. Katman: Hizli Tarayicilar ----------

def scan_akakce(session: cffi_requests.Session, query: str, ref_price: float | None, strict_filter: bool = True) -> list[dict]:
    for q in _build_search_variants(query):
        try:
            url = f"https://www.akakce.com/arama/?q={quote_plus(q)}"
            resp = session.get(url, timeout=15, headers=TR_HEADERS)
            if resp.status_code == 200:
                res = _parse_akakce_html(resp.text, query, ref_price, strict_filter=strict_filter)
                if res:
                    return res
        except Exception:
            pass
    return []


def scan_trendyol_search(session: cffi_requests.Session, query: str, ref_price: float | None, strict_filter: bool = True) -> list[dict]:
    for q in _build_search_variants(query):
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
                if not price:
                    continue
                if strict_filter:
                    if is_accessory(title, query) or not matches_model_tokens(title, query):
                        continue
                    if ref_price and price < ref_price * 0.45:
                        continue
                else:
                    if not matches_brand(title, query):
                        continue
                    if ref_price and price < ref_price * 0.30:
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

def scan_with_playwright(prod: dict, strict_filter: bool = True) -> list[dict]:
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

            for q in _build_search_variants(prod["search_query"])[:2]:
                try:
                    ak_url = f"https://www.akakce.com/arama/?q={quote_plus(q)}"
                    page.goto(ak_url, wait_until="domcontentloaded", timeout=25000)
                    page.wait_for_timeout(2500)
                    res = _parse_akakce_html(page.content(), prod["search_query"], ref, strict_filter=strict_filter)
                    if res:
                        offers.extend(res)
                        break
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


def find_best_offers(session: cffi_requests.Session, prod: dict, state: dict) -> dict:
    """
    Tum kaynaklari tarar; GEMINI_API_KEY aktifse adaylari AI ile onaylar/elenenleri ayirir.
    Donus: {"exact": [...], "alternatives": [...], "rejected": [...], "coupons": [...], "used_ai": bool}
    """
    use_ai = bool(GEMINI_API_KEY)
    strict = not use_ai
    ref = prod.get("reference_price")

    raw_offers, coupons = [], []

    if prod.get("search_query"):
        raw_offers.extend(scan_akakce(session, prod["search_query"], ref, strict_filter=strict))
        raw_offers.extend(scan_trendyol_search(session, prod["search_query"], ref, strict_filter=strict))

    if prod.get("trendyol_id"):
        ty_offers, ty_coupons = scan_trendyol_detail(session, prod["trendyol_id"], prod["original_url"])
        raw_offers.extend(ty_offers)
        coupons.extend(ty_coupons)
    elif prod.get("original_url") and not _is_country_redirect(prod["original_url"]):
        raw_offers.extend(scan_direct_fast(session, prod["original_url"]))

    if not raw_offers:
        raw_offers.extend(scan_with_playwright(prod, strict_filter=strict))

    # Tekillestir ve fiyata gore sirala
    unique = []
    seen_keys = set()
    for o in sorted(raw_offers, key=lambda x: x["price"]):
        key = (o["store"], round(o["price"], 2), o["link"])
        if key not in seen_keys:
            seen_keys.add(key)
            unique.append(o)

    if use_ai and unique:
        exact, alternatives, rejected = ai_verify_offers(prod, unique, state)
        if exact or alternatives or rejected:
            return {
                "exact": exact,
                "alternatives": alternatives,
                "rejected": rejected,
                "coupons": coupons,
                "used_ai": True,
            }

    # AI yoksa veya gecici olarak yanit vermediyse kural tabanli siki filtreyle guvenli donus
    rule_exact = [
        o for o in unique
        if not is_accessory(o["title"], prod["search_query"])
        and matches_model_tokens(o["title"], prod["search_query"])
        and not (ref and o["price"] < ref * 0.45)
    ]
    return {
        "exact": rule_exact,
        "alternatives": [],
        "rejected": [],
        "coupons": coupons,
        "used_ai": False,
    }


# ---------- Kupon ve Sicak Firsat Takibi (AI Destekli) ----------

def _match_and_notify_coupon(state: dict, seen: set, source_name: str, text: str, link: str) -> None:
    low = text.lower()
    if not any(w in low for w in ("kupon", "kod", "indirim", "tık hızı", "sepette", "fırsat")):
        return

    is_general_coupon = any(g in low for g in GENERAL_COUPON_TRIGGERS)

    for prod in state["products"]:
        kws = [k.strip().lower() for k in prod.get("coupon_keywords", "").split(",") if k.strip()]
        keyword_hit = any(kw in low for kw in kws)

        if not keyword_hit and not (GEMINI_API_KEY and is_general_coupon):
            continue

        c_hash = hashlib.sha256(f"{source_name}:{prod['id']}:{link}:{text[:80]}".encode()).hexdigest()
        if c_hash in seen:
            continue

        # Ayni kuponu bir daha kontrol etmemek icin once goruldu olarak isaretle
        seen.add(c_hash)
        state["seen_coupons"].append(c_hash)

        ai_comment = ""
        prob_badge = ""
        if GEMINI_API_KEY:
            ev = ai_evaluate_coupon(prod, source_name, text)
            if ev is not None:
                if not ev.get("relevant") or str(ev.get("probability", "")).lower() == "düşük":
                    # Alakasiz firsat (orn. Philips ampul) -> kullaniciyi rahatsiz etme
                    continue
                prob_badge = f" [AI İhtimal: {ev.get('probability', 'orta').upper()}]"
                ai_comment = str(ev.get("comment", "")).strip()

        short_text = re.sub(r"\s+", " ", text).strip()[:260]
        ai_block = f"\nAI Değerlendirmesi: {ai_comment}\n" if ai_comment else "\n"
        send_tg(
            f"KUPON / FIRSAT ({source_name}){prob_badge}\n"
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
            for wrap in soup.select(".tgme_widget_message_wrap")[-15:]:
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
            for entry in parsed.entries[:15]:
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
            ai_status = "AÇIK (Gemini)" if GEMINI_API_KEY else "KAPALI (GEMINI_API_KEY eklenmemiş)"
            send_tg(
                f"Fiyat ve Kupon Takip Botu Aktif\n"
                f"Yapay Zeka Denetimi: {ai_status}\n\n"
                "• Link at (sonuna hedef fiyat yazabilirsin): https://... 15000\n"
                "• /ekle Philips XC8156/10 — Link olmadan doğrudan model adıyla takip et\n"
                "• /liste — Takip edilen ürünler\n"
                "• /analiz 1 — AI ile ürünün tüm ilan ve ihtimallerini raporla\n"
                "• /hedef 1 14500 — Hedef fiyat belirle\n"
                "• /sorgu 1 Philips XC8156/10 — Arama adını düzelt ve yeniden tara\n"
                "• /kupon 1 philips, xc8156, süpürge — Kupon kelimelerini ayarla\n"
                "• /sil 1 2 — Bir veya birden fazla ürünü sil"
            )
        elif text.startswith("/liste"):
            if not state["products"]:
                send_tg("Liste boş. Bir ürün linki veya /ekle komutu göndererek başla.")
            else:
                lines = [
                    f"#{p['id']} | {p.get('canonical_name') or p['search_query'] or '(İsim belirlenemedi)'}\n"
                    f"  Sorgu: {p['search_query']}\n"
                    f"  Güncel: {fmt_tl(p.get('last_price'))} ({p.get('last_store') or '—'})\n"
                    f"  En Düşük: {fmt_tl(p.get('lowest_price'))} | Hedef: {fmt_tl(p.get('target_price'))}\n"
                    f"  Kupon kelimeleri: {p.get('coupon_keywords') or '—'}"
                    for p in state["products"]
                ]
                send_tg("\n\n".join(lines))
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
                q = ai_info["search_query"] if ai_info else raw_q
                cname = (ai_info.get("canonical_name") if ai_info else None) or raw_q
                kws = (ai_info.get("coupon_keywords") if ai_info else None) or build_smart_query(q)[1]
                pid = state["next_id"]
                state["next_id"] += 1
                state["products"].append({
                    "id": pid,
                    "original_url": f"https://www.akakce.com/arama/?q={quote_plus(q)}",
                    "canonical_name": cname,
                    "search_query": q,
                    "must_have": (ai_info.get("must_have") if ai_info else extract_model_codes(q)) or [],
                    "avoid": (ai_info.get("avoid") if ai_info else []) or [],
                    "ai_confidence": (ai_info.get("confidence") if ai_info else "rule"),
                    "ai_note": (ai_info.get("note") if ai_info else ""),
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
                        ai_info = ai_parse_product(new_q, "", "", new_q)
                        p["search_query"] = new_q
                        p["canonical_name"] = (ai_info.get("canonical_name") if ai_info else None) or new_q
                        p["must_have"] = (ai_info.get("must_have") if ai_info else extract_model_codes(new_q)) or []
                        p["avoid"] = (ai_info.get("avoid") if ai_info else []) or []
                        p["coupon_keywords"] = (ai_info.get("coupon_keywords") if ai_info else None) or build_smart_query(new_q)[1]
                        p["reference_price"] = None
                        p["lowest_price"] = None
                        p["last_price"] = None
                        p["just_added"] = True
                        send_tg(f"#{pid} arama metni '{new_q}' olarak güncellendi, AI doğrulamasıyla yeniden taranıyor...")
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
                send_tg("Kullanım: /kupon 1 philips, xc8156, süpürge, küçük ev aletleri")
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
                pid = state["next_id"]
                state["next_id"] += 1
                state["products"].append({
                    "id": pid,
                    "original_url": info["final_url"],
                    "canonical_name": info["canonical_name"],
                    "search_query": info["search_query"],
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


# ---------- Ana Tarama Dongusu ----------

def _send_analysis_report(p: dict, scan_res: dict) -> None:
    exact = scan_res["exact"]
    alts = scan_res["alternatives"]
    rejected = scan_res["rejected"]
    name = p.get("canonical_name") or p["search_query"]

    lines = [
        f"AI ÜRÜN ANALİZ RAPORU (#{p['id']})",
        f"Hedef Ürün: {name}",
        f"Arama Sorgusu: {p['search_query']}",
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
        scan_res = find_best_offers(session, p, state)
        offers = scan_res["exact"]
        alternatives = scan_res["alternatives"]
        rejected = scan_res["rejected"]
        coupons = scan_res["coupons"]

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
                    f"Ürün #{p['id']} eklendi ancak '{name_hint}' için birebir eşleşen ilan onaylanamadı."
                    f"{alt_block}\n\n"
                    f"Model adını netleştirip yeniden taratmak için: /sorgu {p['id']} Marka Model Adı"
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
                f"Arama sorgusu: {p['search_query']}\n"
                f"Hedef fiyat: {fmt_tl(target)}\n"
                f"Kupon kelimeleri: {p['coupon_keywords']}\n\n"
                f"Onaylanan en iyi fiyatlar:\n{top_lines}"
                f"{notes_block}\n\n"
                f"En ucuz link: {best['link']}\n"
                f"(Detaylı kontrol için /analiz {p['id']})"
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
            c_hash = hashlib.sha256(f"ty:{p['id']}:{c_text}".encode()).hexdigest()
            if c_hash not in seen:
                seen.add(c_hash)
                state["seen_coupons"].append(c_hash)
                send_tg(
                    f"MAĞAZA KUPONU (#{p['id']} - {p.get('canonical_name') or p['search_query']})\n"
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
