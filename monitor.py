#!/usr/bin/env python3
"""
Мониторинг бесплатных генераторов видео (веб-сервисы, бесплатные API, открытые проекты) -> Telegram.
Версия с Groq API (бесплатно, без карты, работает в РФ).
Поиск: Google News RSS (en + ru + запросы по брендам) + DuckDuckGo News/Web + Hacker News + GitHub + dev.to -> анализ через Groq.
Запуск: python monitor.py            (боевой)
        python monitor.py --dry-run  (весь пайплайн, но без отправки в Telegram и без записи state.json)
"""
import json
import os
import re
import html
import time
import unicodedata
import feedparser
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse, urljoin

import requests
from ddgs import DDGS
import sys
from bs4 import BeautifulSoup
try:
    from googlenewsdecoder import gnewsdecoder
except Exception:
    gnewsdecoder = None
from openai import OpenAI

STATE_FILE = Path(__file__).with_name("state.json")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
DRY_RUN = "--dry-run" in sys.argv or os.environ.get("DRY_RUN") == "1"
# False: сервисы, найденные только обычным веб-поиском (лендинги, каталоги, рейтинги), в пост не попадают.
# Новостью считаются только материалы из Google News, новостного поиска DuckDuckGo и источников для разработчиков
# (Hacker News, GitHub, dev.to). Поставь True, чтобы вернуть прежнее поведение.
WEB_RESULTS_CAN_BE_NEWS = False
# Искать бесплатные API и открытые проекты (Hacker News, GitHub, dev.to). False отключает эти источники.
DEV_SOURCES_ENABLED = True
# За сколько дней смотреть источники для разработчиков и «расширенные» запросы Google News
DEV_DAYS = 30
# Сколько символов результатов поиска отправляется в модель. Если Groq отвечает 413/429, уменьши до 8000-9000.
CONTEXT_BUDGET = 11000
# Какая доля контекста максимум отдаётся источникам для разработчиков (GitHub, HN, dev.to) и справочным страницам DuckDuckGo Web.
# Остальное занимают новости, чтобы репозитории не вытесняли запуски сервисов.
DEV_CONTEXT_SHARE = 0.33
WEB_CONTEXT_SHARE = 0.10
# Сколько последних записей истории хранить: state.json не должен расти бесконечно.
MAX_SEEN = 1000

SYSTEM_PROMPT = """Ты — аналитик рынка бесплатных генераторов видео на основе ИИ.
Задача: по предоставленным данным (результаты поиска и тексты страниц) составить отчёт о НОВЫХ платформах и ЗАМЕТНЫХ изменениях условий. Пиши на русском языке.

КРИТЕРИИ ОТБОРА (обязательные):
1. Подходят три вида сервисов (поле service_kind):
   - web: работает напрямую в браузере на сайте сервиса;
   - api: платформа открыла бесплатный API с видеомоделью (нужен ключ, работает через код или готовые обёртки);
   - open_source: открытый проект, который запускается на своём компьютере или сервере и использует бесплатные модели (локально или через чужой бесплатный API).
   Инструменты только через Discord или Telegram-ботов исключаются. Видеофункции внутри музыкальных, дизайнерских и других платформ (например, Suno Visuals: клипы к песням) тоже подходят: они создают видео по запросу пользователя.
2. Бесплатный доступ: стартовые кредиты при регистрации, ежедневно возобновляемые квоты, триал или демо. Включай сервис при ЛЮБОМ бесплатном доступе, даже ограниченном. Если материал о запуске нового видеогенератора ничего не говорит о бесплатном доступе, это НЕ причина отказа: бесплатные условия проверит следующий этап по официальному сайту (в таком случае оставь «не указано» в полях лимитов). Отказывай, только если материал прямо называет доступ платным. Привязку банковской карты не считай препятствием: если источник говорит, требуется ли она, укажи это в notes.
3. Это реальный запуск или изменение лимитов/условий, а не обзор, рейтинг или реклама.

ЧТО ФИКСИРОВАТЬ (только если это прямо указано в источниках):
- Объём бесплатных ресурсов: секунды, генерации или токены; для API — лимит запросов в минуту, если он назван.
- Тип квоты: daily (обновление каждые 24 часа), monthly (ежемесячное обновление), trial (разовый приветственный пакет), rolling (скользящие циклы, например 5-часовые в экосистеме Google).
- Форматы: вертикальный 9:16 (Reels, Shorts, TikTok) и горизонтальный 16:9 (приоритет платформам с 9:16).
- Бесплатное разрешение: 480p, 720p, HD, Full HD.
- Водяные знаки на бесплатном тарифе: есть или нет.
- Режимы: Image-to-Video, Start & End Frame, ИИ-липсинк, нативный звук/речь, Consistent Characters.
- Флагманские модели внутри платформы: Kling, Veo, Seedance, Wan, MiniMax и аналогичные новые.
- Sora (OpenAI) закрыта: приложение 26.04.2026, API 24.09.2026. Не создавай карточку Sora и не называй её доступной. Open-Sora — другой проект, на него это правило не распространяется.
- Доступность в России (напрямую, через VPN, заблокирован) — только если источник это говорит.

СПЕЦИАЛЬНЫЙ ТРИГГЕР — Google NotebookLM:
Сообщай о NotebookLM ТОЛЬКО если появился полноценный художественный видеогенератор по свободному текстовому промпту с нуля, независимый от загруженных документов (в Studio Panel или в коде сервиса). Видеообзоры (Video Overviews) по заметкам и документам, регистрация товарных знаков, переименования и прочие обновления — НЕ триггер.

ИСТОЧНИКИ ДЛЯ РАЗРАБОТЧИКОВ (пометки ОБСУЖДЕНИЕ, РЕПОЗИТОРИЙ, СТАТЬЯ РАЗРАБОТЧИКА):
- По ним можно создавать карточки с service_kind=api или open_source, если платформа или проект реально даёт бесплатную генерацию видео.
- Сервисом считается платформа, которая предоставляет бесплатные модели (например, компания с бесплатным видео-API). Репозиторий-надстройка над чужим бесплатным API отдельным сервисом не является. Если в тексте репозитория сказано «powered by X», «built on X», «на базе X», «free API от X» или нужен ключ API другой компании X, ОБЯЗАТЕЛЬНО сделай ОДНУ карточку на платформу X (service_kind=api, url — сайт платформы, если он назван, иначе пустая строка), а все надстройки над ней перечисли в notes. Несколько надстроек над одной платформой — это одна карточка, а не несколько. Если платформа из материалов не ясна, делай карточку на сам проект (service_kind=open_source).
- Для api и open_source в free_limits пиши, что именно бесплатно, например «бесплатный доступ к видеомодели через API (заявление авторов)». Не оставляй «не указано», если материал называет доступ бесплатным.
- Не называй проект бесплатным, если материал этого прямо не говорит. Заявления «без лимитов» в README и постах авторов считай заявлением самого проекта и добавь в notes: «заявление авторов, не проверено».
- Платформа, запущенная давно, но ещё не попадавшая в список отправленных, считается новой для канала (change=new).

ПРАВИЛА ДОСТОВЕРНОСТИ:
- Используй только факты, явно указанные в источниках. Если параметр не указан, ставь «не указано» в полях карточки и не домысливай; в текстах (summary, notes, details) недостающую информацию просто не упоминай.
- В текстах никогда не ссылайся на «статью», «источник», «публикацию» или «материал»: не пиши «в статье отмечается», «по данным источника», «в источнике нет информации». Излагай факты напрямую, от своего лица. Не делай выводов о намерениях компаний и о будущей доступности.
- Не указывай страну происхождения сервиса или компании, если источник прямо её не называет.
- В summary не утверждай про бесплатные тарифы, если для сервиса в items лимиты не указаны.
- Обзоры, рейтинги и подборки («лучшие», «топ-N», «протестировали», сравнения) НЕ являются новостью о запуске. Не включай сервис только потому, что он упомянут в такой подборке. Включай сервис, только если материал сообщает именно о его запуске, ребрендинге, новой версии или изменении условий. Значение change=new ставь только для реального запуска сервиса (или, для источников разработчиков, когда сервис ещё не отправлялся).
- Источники с пометкой «СПРАВОЧНАЯ СТРАНИЦА» (лендинги сервисов, каталоги, рейтинги) не подтверждают, что сервис новый: по ним нельзя создавать карточки и ставить change=new.
- Если материал сообщает ТОЛЬКО о платной цене (например, «API от $0.08 за секунду» или подписка) и ни о каком бесплатном доступе, не включай сервис.
- Если материал про НОВЫЙ видеогенератор или новую видеофункцию известного сервиса не говорит ни да, ни нет про бесплатный доступ (заголовок про запуск, подробностей нет), всё равно включай сервис и ставь «не указано» в полях лимитов: бесплатные условия проверит следующий этап по официальному сайту. Если в материале сказано, что доступ только платный, не включай.
- Название сервиса (поле name) должно быть именем бренда, продукта или проекта («Suno Visuals», «1min.AI»). Не придумывай название из описания («Free Image-to-Video AI», «AI video generator») и не вставляй в него название издания. Если у сервиса нет собственного названия, не включай его.
- change=updated ставь только если изменились бесплатные условия, лимиты, режимы или видеомодели сервиса. Интеграция моделей для изображений или текста, обновления интерфейса, рекламные анонсы и общие новости — не повод.
- Все текстовые поля (free_limits, notes, details) пиши по-русски, даже если источник на английском.
- Не пиши «без ограничений» и «безлимит», если источник прямо не говорит об отсутствии лимитов на количество генераций.
- Если источник — платный пресс-релиз или рекламный текст (например, businessinsider.com/news/stocks, prnewswire, globenewswire), добавь в notes: «заявление самого сервиса, не проверено».
- Не повторяй сервисы из списка уже отправленных, если нет СУЩЕСТВЕННЫХ изменений (лимиты, триал, условия, режимы, модели).
- Если сервис уже есть в списке отправленных, не ставь change=updated только потому, что в свежих материалах снова упомянуты его условия или название. Нужно прямое сообщение об изменении: новый лимит, тип квоты, доступ, добавленный режим или видеомодель.
- Для change=updated в what_changed назови конкретное новое значение (например, «лимит увеличен до 100 кредитов», «добавлен режим нативного звука», «появился пробный доступ»). Общие фразы вроде «обновились условия» не подходят, если сервис уже отправлялся.
- Если ничего подходящего нет, верни {"has_news": false, "reason": "одним-двумя предложениями: какие 2-3 ближайших кандидата из новостей ты рассмотрел и почему отклонил"}.
- В "details" — по абзацу (3-5 предложений) на каждый сервис: что это, условия, что изменилось. Стиль аналитического отчёта.

Ответ верни СТРОГО одним JSON-объектом без пояснений и без markdown-ограждений:
{
  "has_news": true,
  "headline": "Свежие изменения в условиях бесплатных видеогенераторов",
  "summary": "2-3 предложения о том, что изменилось на рынке",
  "items": [
    {
      "name": "название сервиса",
      "url": "официальная ссылка или ссылка на источник",
      "official_url": "адрес официального сайта сервиса, только если он явно указан в источниках, иначе пустая строка",
      "service_kind": "web|api|open_source",
      "free_limits": "объём бесплатных ресурсов (секунды/генерации/токены)",
      "quota_type": "daily|monthly|trial|rolling|не указано",
      "resolution": "480p|720p|HD|Full HD|не указано",
      "formats": "9:16, 16:9 или не указано",
      "watermark": "есть|нет|не указано",
      "modes": ["функции строго из списка: Image-to-Video, Start & End Frame, липсинк, нативный звук, Consistent Characters, Text-to-Video. Другие функции пиши кратко по-русски, без английских названий"],
      "models": ["Veo", "Kling"],
      "notes": "особенности, доступность в РФ, пометки о достоверности (1-2 предложения)",
      "change": "new|updated",
      "what_changed": "для change=updated обязательно: что именно изменилось в бесплатных условиях, лимитах, режимах или видеомоделях, одним предложением по-русски; для new пустая строка",
      "access_type": "free|trial|trial+free"
    }
  ],
  "details": [
    "**Запуск НазваниеСервиса:** развёрнутый абзац..."
  ]
}"""


# Слова, которые модель добавляет к названию бренда, но которые не меняют сам сервис:
# «MagicShot AI Brand Studio» и «MagicShot» — один и тот же сервис.
NAME_NOISE = {
    "ai", "app", "brand", "video", "videos", "generator", "generators", "studio",
    "official", "site", "website", "tool", "tools", "platform", "online", "free",
    "web", "api", "pro", "suite", "beta", "new",
    "ии", "видео", "генератор", "студия", "бесплатный", "бесплатно", "официальный",
    "сайт", "платформа", "онлайн",
}


def fold_text(value: str) -> str:
    """Единая нормализация: Unicode (NBSP, узкие пробелы, полноширинные символы) и регистр."""
    return unicodedata.normalize("NFKC", str(value or "")).casefold()


def normalize_phrase(value: str) -> str:
    """Текст для сравнения: без регистра и пунктуации, одиночные пробелы."""
    return re.sub(r"\s+", " ", re.sub(r"[^0-9a-zа-яё]+", " ", fold_text(value))).strip()


def service_name_key(name: str) -> str:
    """Ключ бренда без хвостов вроде «AI», «Studio», «Brand»: MagicShot AI Brand Studio -> magicshot."""
    base = re.sub(r"\([^)]*\)", " ", str(name or ""))
    words = re.sub(r"[^0-9a-zа-яё]+", " ", fold_text(base)).split()
    while len(words) > 1 and words[-1] in NAME_NOISE:
        # не оставляем от названия одно общее слово вроде «AI»: иначе разные сервисы склеятся
        if len(words) == 2 and words[0] in NAME_NOISE:
            break
        words.pop()
    return "".join(words)


# Названия режимов, которые модель может написать по-разному, сводятся к одному ключу.
MODE_ALIASES = {
    "image to video": "image-to-video",
    "imagetovideo": "image-to-video",
    "img2vid": "image-to-video",
    "i2v": "image-to-video",
    "text to video": "text-to-video",
    "texttovideo": "text-to-video",
    "t2v": "text-to-video",
    "start end frame": "start-end-frame",
    "start and end frame": "start-end-frame",
    "startendframe": "start-end-frame",
    "липсинк": "lipsync",
    "lip sync": "lipsync",
    "lipsync": "lipsync",
    "нативный звук": "native-audio",
    "native audio": "native-audio",
    "native sound": "native-audio",
    "nativeaudio": "native-audio",
    "consistent characters": "consistent-characters",
    "consistentcharacters": "consistent-characters",
    "согласованность персонажей": "consistent-characters",
    "консистентные персонажи": "consistent-characters",
}


def mode_key(value: str) -> str:
    """Ключ режима: Image-to-Video и image to video — одно и то же."""
    phrase = normalize_phrase(value)
    if not phrase:
        return ""
    compact = phrase.replace(" ", "")
    return MODE_ALIASES.get(phrase) or MODE_ALIASES.get(compact) or compact


# Вендорные приставки в названиях моделей: «Google Veo 3» и «Veo 3» — одна модель.
MODEL_VENDOR_WORDS = {
    "google", "openai", "meta", "bytedance", "alibaba", "adobe", "microsoft",
    "tencent", "deepseek", "minimax", "kuaishou", "nvidia", "amazon", "aws",
}
MODEL_NOISE_WORDS = {"ai", "model", "models", "video", "official", "new"}


def model_key(value: str) -> str:
    """Ключ видеомодели без вендорной приставки, регистра и пунктуации: Google Veo 3 -> veo3."""
    phrase = normalize_phrase(re.sub(r"\.0\b", "", fold_text(value)))
    words = [w for w in phrase.split() if w not in MODEL_NOISE_WORDS]
    while len(words) > 1 and words[0] in MODEL_VENDOR_WORDS:
        words.pop(0)
    return "".join(words)


def state_identity_keys(name: str, host_or_url: str = "") -> set[str]:
    """Ключи, по которым узнаём уже отправленный сервис: бренд и официальный домен."""
    keys = set()
    brand = service_name_key(name)
    if brand:
        keys.add("name:" + brand)
    raw = str(host_or_url or "").strip()
    host = domain(raw) if "://" in raw else raw.lower()
    host = host.removeprefix("www.")
    if host and is_official_candidate(host):
        keys.add("site:" + host)
    return keys


def item_identity_keys(it: dict) -> set[str]:
    keys = state_identity_keys(it.get("name", ""), it.get("url", ""))
    official = str(it.get("official_url") or "").strip()
    if official:
        keys |= state_identity_keys(it.get("name", ""), official)
    return keys


def build_seen_index(seen: list) -> dict[str, dict]:
    index: dict[str, dict] = {}
    for entry in seen:
        if not isinstance(entry, dict):
            continue
        for key in state_identity_keys(entry.get("name", ""), entry.get("domain", "")):
            index[key] = entry
    return index


def dedupe_items(items: list[dict]) -> tuple[list[dict], list[str]]:
    """Убирает один и тот же сервис, если модель вернула его в отчёте дважды под разными названиями."""
    seen_keys: set[str] = set()
    kept: list[dict] = []
    dropped: list[str] = []
    for it in items:
        keys = item_identity_keys(it)
        if keys & seen_keys:
            dropped.append(it.get("name", "?"))
            continue
        seen_keys |= keys
        kept.append(it)
    return kept, dropped


def dedupe_seen(entries: list) -> list:
    """Схлопывает повторы одного сервиса (включая разные написания названия), оставляя последнюю запись."""
    rows = [e for e in (entries or []) if isinstance(e, dict) and str(e.get("name", "")).strip()]
    parent = list(range(len(rows)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[ri] = rj

    owner: dict[str, int] = {}
    for i, entry in enumerate(rows):
        for key in state_identity_keys(entry.get("name", ""), entry.get("domain", "")):
            if key in owner:
                union(i, owner[key])
            else:
                owner[key] = i

    groups: dict[int, list[int]] = {}
    for i in range(len(rows)):
        groups.setdefault(find(i), []).append(i)

    collapsed = []
    for idxs in sorted(groups.values(), key=lambda group: group[-1]):
        latest = dict(rows[idxs[-1]])
        if latest.get("sig"):
            latest["sig"] = normalize_signature(latest["sig"])
            latest.pop("locked", None)
        elif len(idxs) > 1 or any(rows[i].get("locked") for i in idxs):
            # У старых записей нет отпечатка условий. Если сервис уже повторялся,
            # запрещаем дальнейшие «обновления», пока запись не сбросят вручную.
            latest["locked"] = True
        collapsed.append(latest)
    return collapsed[-MAX_SEEN:]


def load_state() -> dict:
    if not STATE_FILE.exists():
        return {"seen": []}
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as e:
        print(f"   state.json не читается ({e}): начинаю с пустой истории")
        return {"seen": []}
    if not isinstance(state, dict):
        return {"seen": []}
    seen = state.get("seen")
    state["seen"] = dedupe_seen(seen if isinstance(seen, list) else [])
    return state


def save_state(state: dict) -> None:
    state["seen"] = dedupe_seen(state.get("seen", []))
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def domain(url: str) -> str:
    return urlparse(url).netloc.lower().removeprefix("www.")


# Слова-мусор: такие результаты отбрасываем до отправки в модель
JUNK_RE = re.compile(
    r"\b(porn\w*|порно\w*|nsfw|hentai|хент\w*|sex|секс\w*|xxx|samsung|oneplus|oppo|смартфон\w*|trademarks?|товарн\w+\s+знак\w*)\b",
    re.IGNORECASE,
)


# Спам-ссылки в Google News: «18+», коды вида {FcS-00}, невидимые символы в начале заголовка
JUNK_EXTRA_RE = re.compile(r"18\+|\{\w{1,6}-\d+\}|[​-‏⁠]{2,}")


def is_junk(title: str, snippet: str = "") -> bool:
    text = f"{title} {snippet}"
    return bool(JUNK_RE.search(text) or JUNK_EXTRA_RE.search(text))


# Подборки, обзоры, инструкции и материалы про распознавание ИИ-видео: это не новости о запусках.
# Проверяется только заголовок, и только для новостных источников (Google News, DuckDuckGo News).
ROUNDUP_RE = re.compile(
    r"\bbest\b|\btop[\s-]?\d+|\b\d+\s+(?:best|top|tools|ways|tips)\b|\bcompar(?:ed|ison|e)\b|\bvs\.?\b|\breviews?\b|\bhow to\b|\bways to\b"
    r"|\bguide\b|\bpremiere\b|\bvideo editors?\b|\bspot a fake\b|\bcheck if\b|\bdeepfakes?\b"
    r"|лучши[ехм]|\bтоп[\s-]?\d+|сравнени|\bобзор|рейтинг|подборк|как (?:проверить|отредактировать|сделать|выбрать)|дипфейк",
    re.IGNORECASE,
)


def is_roundup(title: str) -> bool:
    return bool(ROUNDUP_RE.search(title or ""))


def title_key(title: str) -> str:
    """Ключ для поиска одного и того же материала в разных изданиях: заголовок без « - Издание» и без пунктуации."""
    t = re.sub(r"\s+[-–—|]\s+[^-–—|]{2,40}$", "", title or "")
    return re.sub(r"\W+", " ", t.lower()).strip()


VIDEO_RE = re.compile(
    r"video|видео|ролик|clip|анимац|animat|генерац|generat|sora|veo|kling|seedance|runway|firefly|omni",
    re.IGNORECASE,
)


def is_relevant(title: str, snippet: str = "") -> bool:
    """Оставляем только материалы, где вообще речь о видео или генерации."""
    return bool(VIDEO_RE.search(f"{title} {snippet}"))


FREE_RE = re.compile(r"free|бесплат|open[\s-]?source|unlimited|no limits|без лимит|безлимит|открыт", re.IGNORECASE)


DEV_VIDEO_RE = re.compile(r"\bvideos?\b|видео|text[\s-]to[\s-]video|\bsora\b|\bveo\b|\bkling\b|seedance", re.IGNORECASE)


def is_relevant_dev(title: str, snippet: str = "") -> bool:
    """Для источников разработчиков фильтр строже: должно быть слово video (иначе заходит весь мусор про агентов и редакторы)."""
    return bool(DEV_VIDEO_RE.search(f"{title} {snippet}"))


# Закрытые сервисы: в карточки и списки моделей не попадают.
# Sora закрыта OpenAI (приложение 26.04.2026, API 24.09.2026). Open-Sora и SoraNova под шаблон не подходят.
DEAD_RE = re.compile(r"(?<![\w-])sora(?![a-z])", re.IGNORECASE)


def as_list(v) -> list:
    """Приводит значение к списку строк и убирает «не указано»."""
    if v is None:
        return []
    if isinstance(v, str):
        v = [v]
    out = []
    for x in v:
        x = str(x).strip()
        if x and x.lower() not in ("не указано", "не указаны", "none", "-"):
            out.append(x)
    return out


def clean_html(text: str) -> str:
    return BeautifulSoup(text or "", "html.parser").get_text(" ", strip=True)


def resolve_google_link(link: str) -> str:
    """Google News отдаёт ссылки-редиректы. Пробуем получить настоящий адрес статьи."""
    if "news.google.com" not in link:
        return link
    if gnewsdecoder is None:
        print("   googlenewsdecoder не установлен: ссылки Google News не раскрываются")
        return link
    try:
        res = gnewsdecoder(link, interval=1)
        if (res.get("status") or res.get("success")) and res.get("decoded_url"):
            return res["decoded_url"]
        print(f"   Ссылка Google News не раскрыта: {str(res)[:150]}")
    except Exception as e:
        print(f"   Не удалось раскрыть ссылку Google News: {e}")
    return link


def extract_page_text(url: str, max_chars: int = 3000) -> str:
    """Парсит страницу и извлекает основной текст."""
    try:
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        r = requests.get(url, headers=headers, timeout=10)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "header", "aside", "iframe"]):
            tag.decompose()
        texts = []
        for tag in soup.find_all(["h1", "h2", "h3", "h4", "p", "li"]):
            t = tag.get_text(strip=True)
            if t and len(t) > 20:
                texts.append(t)
        result = "\n".join(texts)
        return result[:max_chars]
    except Exception as e:
        print(f"   Не удалось прочитать {url[:70]}: {e}")
        return ""


def ddg_call(fn, q: str, timelimit: str) -> list:
    """Поиск DuckDuckGo: сначала с фильтром по дате, при неудаче — без него."""
    try:
        return list(fn(q, max_results=5, timelimit=timelimit))
    except Exception as e:
        print(f"   DuckDuckGo: '{q[:45]}' с фильтром по дате не удался ({e}), пробую без него")
        time.sleep(2)
        return list(fn(q, max_results=5))


# ---------- Источники для разработчиков: Hacker News, GitHub, dev.to ----------

HN_QUERIES = [
    "free AI video generator",
    "free video generation API",
    "open source AI video generator",
    "free text to video",
    "free multimodal API text image video",
    "free video model API no limits",
]

GH_QUERIES = [
    "topic:free-video-generator",
    "topic:ai-video-generator",
    "free ai video generator in:name,description",
    "free text-to-video api in:name,description",
]

DEVTO_TAGS = ("ai", "video", "opensource")


def gh_headers() -> dict:
    h = {"Accept": "application/vnd.github+json", "User-Agent": "video-monitor"}
    # Токен необязателен: без него скрипт работает, просто с меньшим лимитом запросов к поиску GitHub
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def fetch_readme(full_name: str, branch: str = "main", max_chars: int = 1200) -> str:
    """Начало README репозитория без картинок и разметки.
    Берётся с raw.githubusercontent.com: этот адрес не входит в лимиты API, токен не нужен."""
    try:
        text = ""
        for name in ("README.md", "readme.md", "README.MD"):
            r = requests.get(f"https://raw.githubusercontent.com/{full_name}/{branch}/{name}",
                             headers={"User-Agent": "video-monitor"}, timeout=15)
            if r.status_code == 200 and r.text.strip():
                text = r.text
                break
        if not text:
            return ""
        text = re.sub(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)", " ", text)  # бейджи со ссылками
        text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)                 # картинки
        text = re.sub(r"<[^>]+>", " ", text)                                # html-теги
        text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)               # ссылки -> текст
        text = re.sub(r"[#*`>|]+", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        return text[:max_chars]
    except Exception as e:
        print(f"   README {full_name} не прочитан: {e}")
        return ""


def search_hn(seen_urls: set) -> list[dict]:
    out = []
    since = int(time.time()) - DEV_DAYS * 86400
    for q in HN_QUERIES:
        try:
            r = requests.get(
                "https://hn.algolia.com/api/v1/search_by_date",
                params={"query": q, "tags": "story", "numericFilters": f"created_at_i>{since}", "hitsPerPage": 8},
                timeout=15,
            )
            r.raise_for_status()
            for h in r.json().get("hits", []):
                title = h.get("title") or ""
                url = h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID')}"
                body = clean_html(h.get("story_text") or "")
                if not title or url in seen_urls or is_junk(title, body) or not is_relevant_dev(title, body):
                    continue
                seen_urls.add(url)
                out.append({"title": title, "snippet": body[:300], "url": url, "source": "hn"})
            time.sleep(0.5)
        except Exception as e:
            print(f"Ошибка Hacker News '{q}': {e}")
    return out


def search_github(seen_urls: set) -> list[dict]:
    out = []
    since = (datetime.now() - timedelta(days=DEV_DAYS)).strftime("%Y-%m-%d")
    readmes = 0
    for q in GH_QUERIES:
        try:
            r = requests.get(
                "https://api.github.com/search/repositories",
                params={"q": f"{q} pushed:>{since} stars:>=3", "sort": "updated", "order": "desc", "per_page": 5},
                headers=gh_headers(),
                timeout=15,
            )
            if r.status_code in (403, 429):
                print("   GitHub: лимит запросов исчерпан, остальные запросы к GitHub пропускаю "
                      "(токен GITHUB_TOKEN в monitor.yml увеличивает лимит)")
                break
            r.raise_for_status()
            for repo in r.json().get("items", []):
                url = repo.get("html_url", "")
                desc = repo.get("description") or ""
                title = f"{repo.get('full_name', '')}: {desc}"[:150]
                if not url or url in seen_urls or is_junk(title) or not is_relevant_dev(title, desc):
                    continue
                seen_urls.add(url)
                snippet = (f"{desc} (звёзд: {repo.get('stargazers_count', 0)}, "
                           f"создан {str(repo.get('created_at', ''))[:10]}, обновлён {str(repo.get('pushed_at', ''))[:10]})")
                item = {"title": title, "snippet": snippet, "url": url, "source": "github", "page_text": ""}
                if readmes < 8:
                    item["page_text"] = fetch_readme(repo.get("full_name", ""), repo.get("default_branch") or "main")
                    readmes += 1
                out.append(item)
            time.sleep(2)  # у поиска GitHub маленький лимит запросов в минуту
        except Exception as e:
            print(f"Ошибка GitHub '{q}': {e}")
    return out


def search_devto(seen_urls: set) -> list[dict]:
    out = []
    for tag in DEVTO_TAGS:
        try:
            r = requests.get(
                "https://dev.to/api/articles",
                params={"tag": tag, "top": DEV_DAYS, "per_page": 30},
                headers={"User-Agent": "video-monitor"},
                timeout=15,
            )
            r.raise_for_status()
            added = 0
            for a in r.json():
                title = a.get("title", "")
                desc = a.get("description", "") or ""
                url = a.get("url", "")
                text = f"{title} {desc}"
                if not url or url in seen_urls or is_junk(title, desc) or not is_relevant_dev(title, desc) or not FREE_RE.search(text):
                    continue
                seen_urls.add(url)
                out.append({"title": title, "snippet": desc[:300], "url": url, "source": "devto"})
                added += 1
                if added >= 6:
                    break
            time.sleep(0.5)
        except Exception as e:
            print(f"Ошибка dev.to '{tag}': {e}")
    return out


def search_dev_sources(seen_urls: set) -> list[dict]:
    results = search_hn(seen_urls) + search_github(seen_urls) + search_devto(seen_urls)
    print(f"   Из источников разработчиков (HN, GitHub, dev.to): {len(results)}")
    return results


# ---------- Google News ----------

# hl/gl/ceid: язык и регион выдачи. Английские запросы в российской выдаче почти ничего не находят,
# поэтому английские идут через en-US, русские через ru-RU.
GNEWS_LANGS = {
    "en": "hl=en-US&gl=US&ceid=US:en",
    "ru": "hl=ru&gl=RU&ceid=RU:ru",
}

GNEWS_EN = [
    "AI video generator free browser",
    "Google NotebookLM update video",
    "Adobe Firefly Video free",
    "EaseMate AI video",
    "new AI video platform launch free credits",
    "free AI video generator launch",
    "AI video generator rebrand",
    "AI video generator launches free credits sign up",
    "AI video studio launch free trial",
    "AI music video generator launch free",
    "AI lyric video generator launch",
    "AI image to video web app launch free daily credits",
]

GNEWS_RU = [
    "бесплатный генератор видео нейросеть запуск",
    "нейросеть для видео бесплатно новый сервис",
    "генератор видео ИИ бесплатные кредиты",
    "ИИ видео доступно в России",
]

# Бренды под наблюдением: по каждому отдельный запрос. Так находятся новые функции и бесплатные лимиты у известных платформ.
GNEWS_BRANDS = [
    "Suno", "1min.AI", "Higgsfield", "Hedra", "Vidu", "Dreamina", "Kling", "Runway", "Pika",
    "Luma Dream Machine", "Hailuo MiniMax", "Seedance", "Veo",
]

# Запросы с расширенным окном (для API и открытых проектов)
GNEWS_DEV = [
    "free AI video generation API unlimited",
    "open-source AI video generator free",
    "free multimodal API video model launch",
]


def gnews_plan() -> list[tuple]:
    """(запрос, окно, язык, сколько материалов брать)"""
    # Пятый элемент: строгий ли фильтр на слова про видео. Для брендовых запросов он выключен:
    # заголовок про Higgsfield или 1min.AI может не содержать слова «video», но новость всё равно важна.
    plan = [(q, "7d", "en", 5, True) for q in GNEWS_EN]
    plan += [(q, "7d", "ru", 5, True) for q in GNEWS_RU]
    plan += [(f"{b} video free credits", "7d", "en", 3, False) for b in GNEWS_BRANDS]
    plan += [(q, f"{DEV_DAYS}d", "en", 5, True) for q in GNEWS_DEV]
    return plan


def search_gnews_query(q: str, win: str, lang: str, limit: int, seen_urls: set, seen_titles: set,
                       strict: bool = True) -> list[dict]:
    url = f"https://news.google.com/rss/search?q={requests.utils.quote(q + ' when:' + win)}&{GNEWS_LANGS[lang]}"
    # Google иногда отдаёт битую ленту (not well-formed): один повтор обычно помогает
    feed = None
    for attempt in range(2):
        try:
            feed = feedparser.parse(url)
        except Exception as e:
            print(f"Ошибка Google News RSS '{q}': {e}")
            feed = None
        if feed is not None and (feed.entries or not getattr(feed, "bozo", 0)):
            break
        if attempt == 0:
            time.sleep(2)
    if feed is None:
        return []
    entries = feed.entries[:limit]
    if not entries and getattr(feed, "bozo", 0):
        print(f"   Google News [{lang}] '{q[:45]}': ошибка разбора ленты ({getattr(feed, 'bozo_exception', '')})")
    out, junk, roundups, dups = [], 0, 0, 0
    for entry in entries:
        link = entry.get("link", "")
        title = entry.get("title", "")
        summary = clean_html(entry.get("summary", ""))
        if not link or link in seen_urls:
            dups += 1
            continue
        if is_junk(title) or (strict and not is_relevant(title, summary)):
            junk += 1
            continue
        if is_roundup(title):
            roundups += 1
            continue
        key = title_key(title)
        if key in seen_titles:
            dups += 1
            continue
        seen_urls.add(link)
        real_link = resolve_google_link(link)
        if real_link != link and real_link in seen_urls:
            dups += 1
            continue
        seen_urls.add(real_link)
        seen_titles.add(key)
        out.append({"title": title, "snippet": summary[:300], "url": real_link, "source": "google_news"})
    print(f"   Google News [{lang}] '{q[:45]}': в выдаче {len(entries)}, добавлено {len(out)}, "
          f"подборок {roundups}, нерелевантных {junk}, повторов {dups}")
    time.sleep(0.5)
    return out


def interleave(buckets: list[list]) -> list:
    """Берёт по одному материалу из каждого запроса по кругу, чтобы поздние запросы (бренды) не вытеснялись ранними."""
    out, i = [], 0
    while any(i < len(b) for b in buckets):
        for b in buckets:
            if i < len(b):
                out.append(b[i])
        i += 1
    return out


def search_and_parse() -> list[dict]:
    """Ищет в Google News RSS, DuckDuckGo News и Web, источниках разработчиков."""
    year = datetime.now().year
    results = []
    seen_urls = set()
    seen_titles = set()

    # 1. Google News RSS (самые свежие пресс-релизы и новости): английские и русские запросы + запросы по брендам
    buckets = [search_gnews_query(q, win, lang, limit, seen_urls, seen_titles, strict)
               for q, win, lang, limit, strict in gnews_plan()]
    gn = interleave(buckets)
    print(f"   Google News: всего материалов {len(gn)}")
    results += gn

    # 2. DuckDuckGo News (новостные статьи из СМИ и блогов)
    ddg_news_queries = [
        f"new free AI video generator browser no credit card {year}",
        f"Google NotebookLM video generation update {year}",
        f"AI video generator available Russia VPN {year}",
        f"AI video generator rebrand launch free credits {year}",
        f"free AI video generation API unlimited {year}",
        f"open-source AI video generator free {year}",
    ]
    for q in ddg_news_queries:
        added = roundups = 0
        try:
            with DDGS() as ddgs:
                hits = ddg_call(ddgs.news, q, "w")
            for h in hits:
                url = h.get("url", "")
                title = h.get("title", "")
                body = h.get("body", "")
                if not url or url in seen_urls or is_junk(title, body) or not is_relevant(title, body):
                    continue
                if is_roundup(title):
                    roundups += 1
                    continue
                key = title_key(title)
                if key in seen_titles:
                    continue
                seen_urls.add(url)
                seen_titles.add(key)
                results.append({"title": title, "snippet": body, "url": url, "source": "ddg_news"})
                added += 1
            print(f"   DDG News '{q[:45]}': в выдаче {len(hits)}, добавлено {added}, подборок {roundups}")
            time.sleep(1)
        except Exception as e:
            print(f"Ошибка DuckDuckGo News '{q}': {e}")

    # 3. DuckDuckGo Web (обычный поиск для полноты картины: форумы, обзоры)
    ddg_web_queries = [
        f'free AI video generator browser "no credit card" {year}',
        f'бесплатный ИИ генератор видео браузер "без карты" {year}',
        f'NotebookLM new features video {year}',
    ]
    for q in ddg_web_queries:
        try:
            with DDGS() as ddgs:
                hits = ddg_call(ddgs.text, q, "m")
            for h in hits:
                url = h.get("href", "")
                if not url or url in seen_urls or is_junk(h.get("title", ""), h.get("body", "")) \
                        or not is_relevant(h.get("title", ""), h.get("body", "")):
                    continue
                seen_urls.add(url)
                results.append({
                    "title": h.get("title", ""),
                    "snippet": h.get("body", ""),
                    "url": url,
                    "source": "ddg_web",
                })
            time.sleep(1)
        except Exception as e:
            print(f"Ошибка DuckDuckGo Web '{q}': {e}")

    # 4. Hacker News, GitHub, dev.to: бесплатные API и открытые проекты
    if DEV_SOURCES_ENABLED:
        results += search_dev_sources(seen_urls)

    print(f"   Всего найдено уникальных ссылок: {len(results)}")

    # Тексты статей не читаем (кроме README репозиториев): условия проверяет второй этап по официальным сайтам.
    for r in results:
        r.setdefault("page_text", "")

    return results


def norm_name(s: str) -> str:
    return re.sub(r"[^a-z0-9а-яё]", "", str(s or "").lower())


def drop_seen_dev(results: list[dict], seen: list[dict]) -> list[dict]:
    """Убирает из dev-источников репозитории и проекты, которые уже отправлялись.
    Иначе они занимают место в контексте и модель снова предлагает их."""
    names = {norm_name(s.get("name", "")) for s in seen if s.get("name")}
    names.discard("")
    long_names = {n for n in names if len(n) >= 6}
    out, dropped = [], []
    for r in results:
        if r.get("source") in DEV_SOURCES:
            haystack = norm_name(r.get("url", "")) + " " + norm_name(r.get("title", ""))
            basename = norm_name(str(r.get("url", "")).rstrip("/").split("/")[-1])
            if basename in names or any(n in haystack for n in long_names):
                dropped.append(r.get("title", "")[:40])
                continue
        out.append(r)
    if dropped:
        print(f"   Уже отправленные проекты убраны из контекста: {len(dropped)}")
    return out


LAUNCH_RE = re.compile(
    r"launch|introduc|unveil|rolls? out|rolling out|debut|releas|announc|\badds\b|\bopens?\b"
    r"|запуст|запуск|представил|выпустил|анонсир|появил",
    re.IGNORECASE,
)


# Платные пресс-релизы: сайты изданий отвечают 402, а сам текст рекламный
PRESS_RE = re.compile(r"/press-release/|einpresswire|prnewswire|globenewswire|businesswire|accesswire|newsfile", re.IGNORECASE)


def enrich_news(results: list[dict], limit: int = 5, chars: int = 600) -> None:
    """Заголовки новостей редко говорят про бесплатные условия. Для первых новостей о запусках читаем начало статьи.
    Статьи про один и тот же сервис (например, десять статей про Suno) читаем один раз."""
    done_brands = set()
    n = 0
    for r in results:
        if n >= limit:
            break
        if r.get("source") not in ("google_news", "ddg_news") or not LAUNCH_RE.search(r.get("title", "")) \
                or PRESS_RE.search(r.get("url", "")):
            continue
        brand = norm_name((r.get("title", "").split() or [""])[0])
        if brand in done_brands:
            continue
        done_brands.add(brand)
        text = extract_page_text(r["url"], max_chars=chars)
        if text:
            r["page_text"] = text
            n += 1
    print(f"   Прочитано начало статей о запусках: {n}")


def call_groq(system: str, user: str, max_tokens: int = 4000) -> dict:
    """Один запрос к Groq, ответ — JSON. При превышении лимита ждёт и повторяет один раз."""
    client = OpenAI(base_url=GROQ_BASE_URL, api_key=os.environ["GROQ_API_KEY"])
    response = None
    for attempt in range(2):
        try:
            response = client.chat.completions.create(
                model=GROQ_MODEL,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                temperature=0.1,
                max_tokens=max_tokens,
                response_format={"type": "json_object"},
            )
            break
        except Exception as e:
            if attempt == 0 and "429" in str(e):
                print("   Лимит Groq, жду 30 секунд и повторяю...")
                time.sleep(30)
                continue
            raise
    text = response.choices[0].message.content
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        raise ValueError(f"Нет JSON в ответе Groq: {text[:500]}")
    return json.loads(match.group(0))


SOURCE_LABELS = {
    "google_news": "НОВОСТЬ",
    "ddg_news": "НОВОСТЬ",
    "hn": "ОБСУЖДЕНИЕ (Hacker News)",
    "github": "РЕПОЗИТОРИЙ (GitHub)",
    "devto": "СТАТЬЯ РАЗРАБОТЧИКА (dev.to)",
}
# Новости идут первыми, источники разработчиков и справочные страницы в конце
CONTEXT_ORDER = ("google_news", "ddg_news", "github", "hn", "devto", "ddg_web")
DEV_SOURCES = ("github", "hn", "devto")
# Сколько новостей про один и тот же сервис попадает в контекст (десять статей про Suno занимают всё место)
BRAND_CAP = 3


def build_context(search_results: list[dict], budget: int = CONTEXT_BUDGET) -> str:
    """Собирает контекст для модели по кругу из разных источников.
    Источники разработчиков и справочные страницы ограничены долей бюджета, остальное занимают новости."""
    groups: dict[str, list[dict]] = {}
    for r in search_results:
        groups.setdefault(r.get("source", ""), []).append(r)
    order = [g for g in CONTEXT_ORDER if g in groups] + [g for g in groups if g not in CONTEXT_ORDER]
    caps = {"dev": int(budget * DEV_CONTEXT_SHARE), "web": int(budget * WEB_CONTEXT_SHARE)}
    spent = {"dev": 0, "web": 0}
    taken: dict[str, int] = {}
    parts, used, i = [], 0, 0
    skipped: list[tuple] = []
    brand_count: dict[str, int] = {}
    done = False
    while not done and any(i < len(groups[g]) for g in order):
        for g in order:
            if i >= len(groups[g]):
                continue
            r = groups[g][i]
            if g in ("google_news", "ddg_news"):
                # не больше BRAND_CAP новостей про один и тот же сервис (по первому слову заголовка)
                brand = norm_name((str(r["title"]).split() or [""])[0])
                if brand and brand not in GENERIC_NAME_WORDS:
                    if brand_count.get(brand, 0) >= BRAND_CAP:
                        continue
                    brand_count[brand] = brand_count.get(brand, 0) + 1
            kind = SOURCE_LABELS.get(r.get("source"), "СПРАВОЧНАЯ СТРАНИЦА (не новость)")
            snip = str(r["snippet"])[:300]
            if norm_name(snip).startswith(norm_name(r["title"])[:40]):
                snip = ""  # сниппет Google News часто просто повторяет заголовок
            part = f"[{kind}] {r['title']}\nURL: {r['url']}" + (f"\nСниппет: {snip}" if snip else "")
            if r.get("page_text"):
                part += f"\nТекст со страницы:\n{r['page_text'][:800]}"
            bucket = "dev" if g in DEV_SOURCES else ("web" if g == "ddg_web" else None)
            if bucket and spent[bucket] + len(part) > caps[bucket]:
                skipped.append((g, part))
                continue
            if used + len(part) > budget:
                done = True
                break
            parts.append(part)
            used += len(part)
            taken[g] = taken.get(g, 0) + 1
            if bucket:
                spent[bucket] += len(part)
        i += 1
    # Если новостей мало и бюджет не исчерпан, добираем отложенные репозитории и справочные страницы
    for g, part in skipped:
        if used + len(part) > budget:
            continue
        parts.append(part)
        used += len(part)
        taken[g] = taken.get(g, 0) + 1
    shown =", ".join(f"{g}: {taken.get(g, 0)} из {len(groups[g])}" for g in order)
    print(f"   В контекст модели попало ({used} из {budget} символов): {shown}")
    return "\n\n---\n\n".join(f"{n}. {p}" for n, p in enumerate(parts, 1))


def ask_groq(search_results: list[dict], seen: list[dict]) -> dict:
    today = datetime.now().strftime("%d.%m.%Y")
    seen_text = "\n".join(f"- {s['name']} ({s['domain']}), {s['date']}" for s in seen[-80:]) or "(пусто)"
    context = build_context(search_results)

    prompt = f"""Сегодня {today}.

Уже отправленные сервисы (не предлагай их, если нет серьёзных изменений):
{seen_text}

Данные для анализа:
{context}

Проанализируй данные и верни СТРОГО JSON согласно инструкции в системном промпте."""

    return call_groq(SYSTEM_PROMPT, prompt, 8000)


# ---------- Этап 2: проверка условий на официальном сайте сервиса ----------

NOT_OFFICIAL = (
    "news.google.com", "google.com", "youtube.com", "youtu.be", "reddit.com", "habr.com", "vc.ru",
    "businessinsider.com", "techcrunch.com", "theverge.com", "medium.com", "msn.com", "wikipedia.org",
    "twitter.com", "x.com", "facebook.com", "linkedin.com", "t.me", "tiktok.com", "github.com",
    "producthunt.com", "aiservicesindex.com", "aitoolnet.com", "toolify.ai", "futurepedia.io", "theresanaiforthat.com", "aitools.fyi", "toolradar.com", "feedough.com", "felloai.com", "pexo.ai", "tenchat.ru", "dzen.ru", "yandex.ru", "bing.com",
    "dev.to", "ycombinator.com", "hn.svelte.dev", "alternativeto.net", "freellm.net", "free-llm.com", "skillselion.com",
    "glama.ai", "juejin.cn", "docker.com", "npmjs.com", "pypi.org", "huggingface.co", "skool.com", "kocpc.com.tw",
)

VERIFY_PROMPT = """Ты проверяешь условия бесплатного доступа AI-видеогенератора ТОЛЬКО по текстам с его собственного сайта.
Используй исключительно факты из предоставленных текстов. Если параметр не указан, пиши «не указано». Ничего не домысливай и не указывай страну происхождения.
Для API-платформ в free_limits укажи также лимит запросов в минуту, если он назван.
Верни СТРОГО один JSON-объект:
{
  "official_site": "да, если сайт принадлежит самому сервису или компании-разработчику; нет, если это сторонний сайт, фан-сайт, перепродавец чужих моделей, каталог или в тексте есть оговорка вроде «не аффилирован», «unofficial», «independent»",
  "free_access": "да|нет|не указано",
  "free_limits": "бесплатные лимиты именно на ГЕНЕРАЦИЮ ВИДЕО: кредиты, секунды, генерации (кратко, по-русски). Если на сайте указаны лимиты только для изображений или текста, напиши «для видео не указано (для изображений: ...)»",
  "quota_type": "daily|monthly|trial|rolling|не указано",
  "resolution": "480p|720p|HD|Full HD|не указано",
  "formats": "9:16, 16:9 или не указано",
  "watermark": "есть|нет|не указано",
  "modes": ["функции строго из списка: Image-to-Video, Start & End Frame, липсинк, нативный звук, Consistent Characters, Text-to-Video. Другие функции пиши кратко по-русски, без английских названий"],
  "models": ["названия видеомоделей, доступных в сервисе"],
  "card_required": "да|нет|не указано",
  "russia": "напрямую|через VPN|заблокирован|не указано"
}"""


# Слова, которые сами по себе не являются названием бренда: по ним нельзя искать официальный сайт
GENERIC_NAME_WORDS = {
    "free", "ai", "video", "videos", "image", "images", "to", "the", "a", "an", "best", "new", "generator", "generators",
    "online", "text", "studio", "app", "tool", "tools", "maker", "creator", "platform", "from", "for", "and", "with",
    "open", "source", "api", "web", "browser", "clip", "clips", "animation", "animated",
}


def is_generic_name(name: str) -> bool:
    """«Free Image-to-Video AI» и подобные названия-описания: у них нет собственного бренда."""
    base = re.sub(r"\([^)]*\)", " ", str(name or ""))
    if re.search(r"[А-Яа-яЁё]", base):
        return False
    words = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", base)]
    return not words or all(w in GENERIC_NAME_WORDS for w in words)


def is_official_candidate(host: str) -> bool:
    return not any(host == d or host.endswith("." + d) for d in NOT_OFFICIAL)


KNOWN_SITES = [
    (r"\bgemini\b|\bveo\b|\bomni\b", "https://gemini.google.com"),
    (r"notebook\s?lm", "https://notebooklm.google.com"),
    (r"google vids|\bvids\b", "https://workspace.google.com/products/vids"),
    (r"firefly", "https://firefly.adobe.com"),
    (r"\bkling\b", "https://klingai.com"),
    (r"\brunway\b", "https://runwayml.com"),
    (r"minimax|hailuo", "https://www.minimax.io"),
    (r"dreamina|capcut", "https://dreamina.capcut.com"),
    (r"\bpika\b", "https://pika.art"),
    (r"\bluma\b", "https://lumalabs.ai"),
    (r"\bagnes\b", "https://agnes-ai.com"),
    (r"\bsuno\b", "https://suno.com"),
    (r"1min", "https://1min.ai"),
    (r"higgsfield", "https://higgsfield.ai"),
    (r"\bhedra\b", "https://www.hedra.com"),
    (r"\bvidu\b", "https://www.vidu.com"),
]


def find_official_site(item: dict) -> str:
    low = item.get("name", "").lower()
    for pattern, url in KNOWN_SITES:
        if re.search(pattern, low):
            return url
    # название может быть самим адресом сайта (GoViral.im)
    m = DOMAIN_NAME_RE.search(item.get("name", ""))
    if m and is_official_candidate(m.group(1).lower()):
        site = "https://" + m.group(1).lower()
        if len(extract_page_text(site, max_chars=800)) > 150:
            return site
    # в статье, откуда пришла новость, обычно есть ссылка на сайт сервиса
    site = site_from_article(item)
    if site:
        return site
    return find_site_by_search(item)


DOMAIN_NAME_RE = re.compile(r"\b([A-Za-z0-9-]{2,}\.(?:ai|com|io|im|co|app|video|tv|net|org|so|dev|studio|me|xyz))\b", re.IGNORECASE)


def site_from_article(item: dict) -> str:
    """Ищет в статье, откуда пришла новость, ссылку на сайт сервиса."""
    src = str(item.get("source_url") or item.get("url") or "")
    words = [w for w in re.findall(r"[A-Za-z0-9]+", re.sub(r"\([^)]*\)", " ", item.get("name", "")))
             if w.lower() not in GENERIC_NAME_WORDS]
    token = words[0].lower() if words else ""
    if len(token) < 4 or not src.startswith("http"):
        return ""
    try:
        r = requests.get(src, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}, timeout=10)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
    except Exception as e:
        print(f"   Статья {src[:60]} не открылась: {e}")
        return ""
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if not href.startswith("http"):
            continue
        host = domain(href)
        if host and host != domain(src) and is_official_candidate(host) and token in host.replace("-", ""):
            p = urlparse(href)
            return f"{p.scheme}://{p.netloc}"
    return ""


def find_site_by_search(item: dict) -> str:
    name = item.get("name", "")
    words = [w for w in re.findall(r"[A-Za-z0-9]+", re.sub(r"\([^)]*\)", " ", name)) if w.lower() not in GENERIC_NAME_WORDS]
    token = words[0].lower() if words else ""
    hint = item.get("official_url") or ""
    if hint.startswith("http") and is_official_candidate(domain(hint)) and (not token or token in domain(hint).replace("-", "")):
        p = urlparse(hint)
        return f"{p.scheme}://{p.netloc}"
    if len(token) < 3:
        return ""
    for q in (f"{name} official site", f"{name} pricing free credits", name):
        try:
            with DDGS() as ddgs:
                hits = list(ddgs.text(q, max_results=8))
        except Exception as e:
            print(f"   Поиск сайта '{q}' не удался: {e}")
            time.sleep(2)
            continue
        for h in hits:
            u = h.get("href", "")
            host = domain(u)
            if u and is_official_candidate(host) and token in host.replace("-", ""):
                p = urlparse(u)
                return f"{p.scheme}://{p.netloc}"
        time.sleep(1)
    # запасной вариант: пробуем типичные адреса и проверяем, что на странице упомянуто название
    for tld in (".com", ".ai", ".io", ".video", ".app"):
        site = f"https://{token}{tld}"
        text = extract_page_text(site, max_chars=1500)
        if len(text) > 150 and token in text.lower():
            return site
    return ""


PRICE_RE = re.compile(r"pric|plan|subscri|credit|тариф|цен", re.IGNORECASE)


def find_price_links(site: str, limit: int = 2) -> list[str]:
    """Ищет на главной странице ссылки на тарифы, кредиты и планы."""
    try:
        r = requests.get(site, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}, timeout=10)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
    except Exception:
        return []
    host = domain(site)
    found: list[str] = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        label = a.get_text(" ", strip=True)
        if not (PRICE_RE.search(href) or PRICE_RE.search(label)):
            continue
        full = urljoin(site.rstrip("/") + "/", href).split("#")[0]
        if domain(full) != host or full.rstrip("/") == site.rstrip("/") or full in found:
            continue
        found.append(full)
        if len(found) >= limit:
            break
    return found


def fetch_site_texts(site: str) -> str:
    base = site.rstrip("/")
    urls = [base] + find_price_links(site) + [base + "/pricing", base + "/plans"]
    parts, tried = [], set()
    for u in urls:
        if u in tried:
            continue
        tried.add(u)
        t = extract_page_text(u, max_chars=2500)
        if len(t) > 150:
            parts.append(f"[{u}]\n{t}")
        time.sleep(0.5)
        if len(parts) >= 3:
            break
    return "\n\n".join(parts)


def merge_site_data(it: dict, data: dict, notes: list) -> None:
    found_limits = False
    for key in ("free_limits", "quota_type", "resolution", "formats", "watermark"):
        v = data.get(key)
        if v and v != "не указано":
            old = str(it.get(key, "")).strip().lower()
            if key == "free_limits" and v.lower().startswith("для видео не указано") and old not in ("", "не указано"):
                continue
            it[key] = v
            if key == "free_limits":
                found_limits = True
    for key in ("modes", "models"):
        vals = as_list(data.get(key))
        if vals:
            it[key] = vals
    it["free_access"] = data.get("free_access", "не указано")
    if data.get("card_required") == "нет":
        notes.append("Привязка карты не требуется.")
    elif data.get("card_required") == "да":
        notes.append("Требуется привязка карты.")
    if data.get("russia") and data["russia"] != "не указано":
        notes.append(f"Доступность в РФ: {data['russia']}.")
    if data.get("free_access") == "нет" and not found_limits:
        notes.append("На сайте бесплатный доступ не обнаружен.")


def verify_items(items: list[dict]) -> None:
    """Для каждого сервиса пытаемся подтвердить условия по его официальному сайту."""
    for it in items:
        name = it.get("name", "")
        it.setdefault("source_url", it.get("url", ""))
        old_notes = it.get("notes", "")
        if str(it.get("service_kind", "web")).strip().lower() == "open_source":
            # у открытого проекта нет сайта с тарифами: данные берутся из README на первом этапе
            print(f"   {name}: открытый проект, проверка по сайту пропущена")
            continue
        notes = []
        verified = False
        try:
            site = find_official_site(it)
            if not site:
                print(f"   {name}: официальный сайт не найден")
            else:
                text = fetch_site_texts(site)
                print(f"   {name}: сайт {site}, прочитано {len(text)} символов")
                if len(text) < 300:
                    print(f"   {name}: мало текста (возможно, страница грузится скриптами)")
                    it["url"] = site
                else:
                    data = call_groq(VERIFY_PROMPT, f"Сервис: {name}\nСайт: {site}\n\n{text[:7000]}", 1500)
                    time.sleep(3)
                    if str(data.get("official_site", "да")).strip().lower().startswith("нет"):
                        print(f"   {name}: {site} похож на неофициальный сайт, данные с него не используются")
                    else:
                        it["url"] = site
                        merge_site_data(it, data, notes)
                        verified = True
        except Exception as e:
            print(f"   Проверка '{name}' не удалась: {e}")
        if not verified and old_notes:
            notes = [old_notes] + notes
        # если сайт проверен, заметка первого этапа могла противоречить данным сайта, поэтому берём только данные сайта
        it["notes"] = " ".join(n.strip() for n in notes if n)


NEWS_VERIFY_PROMPT = """Ты извлекаешь условия бесплатного доступа AI-видеогенератора ТОЛЬКО из текстов статей о нём.
Используй исключительно факты из предоставленных текстов. Если параметр не указан, пиши «не указано». Ничего не домысливай и не указывай страну происхождения.
Если в текстах сказано, что бесплатного доступа нет и доступны только платные планы, укажи free_access «нет».
Верни СТРОГО один JSON-объект:
{
  "free_access": "да|нет|не указано",
  "free_limits": "бесплатные лимиты именно на ГЕНЕРАЦИЮ ВИДЕО: кредиты, секунды, генерации (кратко, по-русски). Если для видео не указано, напиши «для видео не указано»",
  "quota_type": "daily|monthly|trial|rolling|не указано",
  "resolution": "480p|720p|HD|Full HD|не указано",
  "formats": "9:16, 16:9 или не указано",
  "watermark": "есть|нет|не указано",
  "modes": ["функции строго из списка: Image-to-Video, Start & End Frame, липсинк, нативный звук, Consistent Characters, Text-to-Video. Другие функции пиши кратко по-русски, без английских названий"],
  "models": ["названия видеомоделей"],
  "card_required": "да|нет|не указано",
  "russia": "напрямую|через VPN|заблокирован|не указано"
}"""

FREE_HINT_RE = re.compile(r"credit|free|pric|plan|бесплат|тариф|кредит|цен", re.IGNORECASE)


def verify_from_news(it: dict, results: list[dict]) -> None:
    """Если сайт сервиса не подтвердил бесплатные условия на видео (например, у Suno они описаны не на главной),
    читаем несколько новостных статей о сервисе и берём условия из них."""
    name = it.get("name", "")
    words = [w for w in re.findall(r"[A-Za-z0-9]+", re.sub(r"\([^)]*\)", " ", name)) if w.lower() not in GENERIC_NAME_WORDS]
    brand = norm_name(words[0]) if words else ""
    if len(brand) < 4:
        return
    cands = [r for r in results if r.get("source") in ("google_news", "ddg_news")
             and brand in norm_name(r.get("title", "")) and not PRESS_RE.search(r.get("url", ""))]
    urls: list[str] = []
    for r in sorted(cands, key=lambda r: 0 if FREE_HINT_RE.search(r.get("title", "")) else 1):
        if r["url"] not in urls:
            urls.append(r["url"])
    src = it.get("source_url")
    if src and src not in urls and not PRESS_RE.search(src) and "github.com" not in src:
        urls.insert(0, src)
    parts = []
    for u in urls[:5]:
        t = extract_page_text(u, max_chars=2500)
        if len(t) > 200:
            parts.append(f"[{domain(u)}]\n{t}")
        if len(parts) >= 3:
            break
    if not parts:
        print(f"   {name}: статей о сервисе для проверки не нашлось")
        return
    try:
        data = call_groq(NEWS_VERIFY_PROMPT, f"Сервис: {name}\n\n" + "\n\n".join(parts)[:7000], 1500)
        time.sleep(3)
    except Exception as e:
        print(f"   Проверка '{name}' по новостям не удалась: {e}")
        return
    notes: list[str] = []
    merge_site_data(it, data, notes)
    it["notes"] = " ".join(n.strip() for n in notes if n)
    print(f"   {name}: условия по статьям ({len(parts)} шт.): доступ={data.get('free_access')}, "
          f"лимиты={str(data.get('free_limits'))[:80]}")


ALLOWED_MODES = {"image-to-video", "start & end frame", "липсинк", "нативный звук", "consistent characters", "text-to-video"}


def dedupe_models(models: list) -> list:
    """Убирает повторы и общие названия, если рядом есть уточнённые (Seedance и Seedance 2.5)."""
    out = []
    for m in models:
        low = m.lower()
        if any(o.lower() == low for o in out):
            continue
        out.append(m)
    return [m for m in out if not any(o.lower().startswith(m.lower() + " ") for o in out)]


UNKNOWN_VALUES = {"", "не указано", "не указана", "не указаны", "неизвестно", "unknown", "n/a", "нет данных"}
LIMIT_WORDS_RE = re.compile(r"лимит|кредит|секунд|генерац|токен|запрос|квот|тариф|стоимост|цен", re.IGNORECASE)
QUOTA_CLAIM_WORDS = {
    "daily": ("ежеднев", "в день", "каждые 24", "дневн"),
    "monthly": ("ежемесяч", "в месяц", "месячн"),
    "trial": ("триал", "пробн", "разов", "стартов", "приветствен"),
    "rolling": ("скользящ", "каждые", "цикл", "окн"),
}
ACCESS_CLAIM_WORDS = {
    "free": ("бесплат", "free"),
    "trial": ("триал", "пробн", "trial"),
}
MODE_CLAIM_WORDS = {
    "image-to-video": ("image-to-video", "image to video", "изображен", "фото", "кадр"),
    "text-to-video": ("text-to-video", "text to video", "текст", "промпт"),
    "start-end-frame": ("start", "end frame", "стартов", "первый кадр", "последн"),
    "lipsync": ("липсинк", "lip sync", "lipsync", "синхрон", "губ"),
    "native-audio": ("нативн", "звук", "аудио", "озвуч", "native audio", "native sound"),
    "consistent-characters": ("consistent", "персонаж", "согласован", "консистент"),
}


def _is_unknown(value) -> bool:
    text = re.sub(r"\s+", " ", fold_text(value)).strip()
    return not text or text in UNKNOWN_VALUES


def _normalized_set(values, keyfn) -> list[str]:
    """Канонический набор для отпечатка: без регистра, пробелов и «не указано»."""
    out = set()
    for value in as_list(values):
        if _is_unknown(value):
            continue
        key = keyfn(value)
        if key:
            out.add(key)
    return sorted(out)


def _numbers(values) -> list[str]:
    if isinstance(values, str):
        values = [values]
    elif not isinstance(values, (list, tuple, set)):
        values = []
    return sorted({str(v).strip().replace(",", ".") for v in values if str(v).strip()})


def update_signature(it: dict) -> dict:
    """Отпечаток условий сервиса в каноническом виде.

    Названия моделей и режимов нормализуются, поэтому «Google Veo 3» и «Veo 3»,
    «Text-to-Video» и «text to video» не создают ложного изменения.
    """
    limits = fold_text(it.get("free_limits", ""))
    return {
        "nums": _numbers(re.findall(r"\d+(?:[.,]\d+)?", limits)),
        "models": _normalized_set(it.get("models"), model_key),
        "modes": _normalized_set(it.get("modes"), mode_key),
        "quota": normalize_phrase(it.get("quota_type", "")),
        "access": normalize_phrase(it.get("access_type", "")),
    }


def normalize_signature(sig: dict) -> dict:
    """Приводит сохранённый отпечаток к тому же виду, что и update_signature."""
    sig = sig if isinstance(sig, dict) else {}
    return {
        "nums": _numbers(sig.get("nums")),
        "models": _normalized_set(sig.get("models"), model_key),
        "modes": _normalized_set(sig.get("modes"), mode_key),
        "quota": normalize_phrase(sig.get("quota", "")),
        "access": normalize_phrase(sig.get("access", "")),
    }


def _numbers_in(text: str) -> set[str]:
    return {n.replace(",", ".") for n in re.findall(r"\d+(?:[.,]\d+)?", fold_text(text))}


def _quota_claim_ok(new_quota: str, claim: str) -> bool:
    words = QUOTA_CLAIM_WORDS.get(new_quota)
    if words:
        return any(w in claim for w in words)
    return bool(new_quota) and new_quota in claim


def _access_claim_ok(new_access: str, claim: str) -> bool:
    if new_access == "trial+free":
        has_free = any(w in claim for w in ("бесплат", "free"))
        has_trial = any(w in claim for w in ("триал", "пробн", "trial"))
        return has_free and has_trial
    words = ACCESS_CLAIM_WORDS.get(new_access)
    if words:
        return any(w in claim for w in words)
    return bool(new_access) and new_access in claim


def _feature_claim_ok(value: str, claim: str, field: str) -> bool:
    """Описание изменения должно назвать добавленную модель или режим, а не «обновлены условия»."""
    keyfn = model_key if field == "models" else mode_key
    key = keyfn(value)
    compact_key = re.sub(r"[^0-9a-zа-яё]+", "", key)
    compact_claim = re.sub(r"[^0-9a-zа-яё]+", "", claim)
    if len(compact_key) >= 3 and compact_key in compact_claim:
        return True
    if field == "modes":
        return any(w in claim for w in MODE_CLAIM_WORDS.get(key, ()))
    return False


def confirm_update(it: dict, prev_sig: dict) -> tuple[bool, str]:
    """Подтверждено ли обновление: только конкретное изменение относительно прошлой отправки.

    Не считаем обновлением:
    - колебания в перечне режимов/моделей, если в what_changed нет нового режима/модели;
    - «появившиеся» данные, которых раньше не было в отпечатке (неизвестно -> известно);
    - удаление режимов/моделей без добавления.
    """
    old_sig = normalize_signature(prev_sig)
    new_sig = update_signature(it)
    if old_sig == new_sig:
        return False, "условия не изменились"

    claim = normalize_phrase(it.get("what_changed", ""))
    if not claim:
        return False, "нет описания изменения"

    # Числа лимитов: нужны и старые, и новые значения, а новое число должно быть названо в описании.
    if old_sig["nums"] and new_sig["nums"] and old_sig["nums"] != new_sig["nums"]:
        if LIMIT_WORDS_RE.search(claim) and _numbers_in(claim) & set(new_sig["nums"]):
            return True, ""

    # Квота и тип доступа: меняем только конкретное значение на конкретное, название — в описании.
    for field, checker in (("quota", _quota_claim_ok), ("access", _access_claim_ok)):
        old_value, new_value = old_sig[field], new_sig[field]
        if _is_unknown(old_value) or _is_unknown(new_value) or old_value == new_value:
            continue
        if checker(new_value, claim):
            return True, ""

    # Режимы и модели: засчитываем только добавление и только если оно названо в what_changed.
    for field in ("models", "modes"):
        old_keys = set(old_sig[field])
        if not old_keys:
            continue
        for value in as_list(it.get(field)):
            key = model_key(value) if field == "models" else mode_key(value)
            if key and key not in old_keys and _feature_claim_ok(value, claim, field):
                return True, ""

    if (old_sig["nums"] != new_sig["nums"] or old_sig["quota"] != new_sig["quota"]
            or old_sig["access"] != new_sig["access"]):
        return False, "описание не подтверждает изменение условий"
    return False, "условия не изменились по существу"


def filter_unconfirmed_updates(items: list[dict], seen: list[dict]) -> tuple[list[dict], list[str]]:
    """change=updated пропускаем только при подтверждённом изменении относительно последней отправки."""
    index = build_seen_index(seen)
    kept: list[dict] = []
    dropped: list[str] = []
    for it in items:
        if it.get("change") != "updated":
            kept.append(it)
            continue
        matches = [index[key] for key in item_identity_keys(it) if key in index]
        if not matches:
            it["change"] = "new"  # сервис ещё не отправлялся — это не обновление
            kept.append(it)
            continue
        prev = matches[-1]
        prev_sig = prev.get("sig")
        if not isinstance(prev_sig, dict) or not prev_sig:
            # Без отпечатка прошлой отправки нельзя доказать, что условия изменились.
            dropped.append(f"{it.get('name', '?')} (нет отпечатка прошлой отправки)")
            continue
        confirmed, reason = confirm_update(it, prev_sig)
        if confirmed:
            kept.append(it)
        else:
            dropped.append(f"{it.get('name', '?')} ({reason})")
    return kept, dropped


def has_data(it: dict) -> bool:
    """Есть ли подтверждение бесплатного доступа: лимиты, тип квоты или явное «да» с сайта."""
    for k in ("free_limits", "quota_type"):
        if str(it.get(k, "")).strip().lower() not in ("", "не указано", "для видео не указано"):
            return True
    if str(it.get("free_access", "")).strip().lower() == "да":
        return True
    # API и открытые проекты: у них нет тарифов, достаточно, чтобы карточка называла доступ бесплатным
    if str(it.get("service_kind", "web")).strip().lower() in ("api", "open_source"):
        return bool(FREE_RE.search(f"{it.get('notes', '')} {it.get('free_limits', '')}"))
    return False


def mostly_latin(text: str) -> bool:
    lat = len(re.findall(r"[A-Za-z]", text or ""))
    cyr = len(re.findall(r"[А-Яа-яЁё]", text or ""))
    return lat > 12 and lat > cyr


TRANSLATE_PROMPT = """Переведи на русский язык значения полей, сохранив смысл и числа. Названия сервисов, моделей и технические термины (Image-to-Video, 720p, Full HD и т.п.) оставь как есть. Ничего не добавляй.
Верни СТРОГО один JSON-объект с теми же ключами, что во входных данных."""


def translate_items(items: list[dict]) -> None:
    """Если в карточке остался английский текст (лимиты, заметки), переводим его на русский."""
    todo = {}
    for i, it in enumerate(items):
        for key in ("free_limits", "notes"):
            if mostly_latin(str(it.get(key, ""))):
                todo[f"{i}:{key}"] = it[key]
        extra = [m for m in as_list(it.get("modes")) if m.lower() not in ALLOWED_MODES and re.search(r"[A-Za-z]", m) and not re.search(r"[А-Яа-яЁё]", m)]
        if extra:
            todo[f"{i}:modes"] = "; ".join(extra)
    if not todo:
        return
    try:
        res = call_groq(TRANSLATE_PROMPT, json.dumps(todo, ensure_ascii=False), 1500)
        for k, v in todo.items():
            i, key = k.split(":")
            if not (isinstance(res.get(k), str) and res[k].strip()):
                continue
            if key == "modes":
                keep = [m for m in as_list(items[int(i)].get("modes")) if m.lower() in ALLOWED_MODES or re.search(r"[А-Яа-яЁё]", m)]
                items[int(i)]["modes"] = keep + [x.strip() for x in res[k].split(";") if x.strip()]
            else:
                items[int(i)][key] = res[k].strip()
    except Exception as e:
        print(f"   Не удалось перевести английский текст: {e}")


REPORT_PROMPT = """Составь текст отчёта ТОЛЬКО по данным из предоставленного JSON со списком сервисов.
Не добавляй фактов, которых там нет. Не указывай страну происхождения сервисов и компаний. Параметры со значением «не указано» не упоминай вообще. Никогда не ссылайся на «статью», «источник» или «публикацию»: не пиши «в статье отмечается», «по данным источника». Излагай факты напрямую.
Утверждения о бесплатных кредитах, лимитах и отсутствии карты относи только к тем сервисам, у которых это есть в данных. Если данных о сервисе нет, не называй его и не пиши о нём в summary.
Если у сервиса есть поле what_changed, в первом предложении абзаца опиши, что именно изменилось. Не используй оценочные слова («мощный», «полный набор функций», «революционный»).
Если service_kind равен api, одной фразой скажи, что нужен API-ключ и генерация идёт через код или готовые обёртки. Если service_kind равен open_source, одной фразой скажи, что проект запускается на своём компьютере или сервере.
Не упоминай проверку условий и слова «на официальном сайте». Не пиши фраз вроде «не указано», «информация отсутствует», «детали не раскрыты»: если данных нет, просто ничего об этом не говори. Если у сервиса мало данных, опиши его одним коротким предложением. Не начинай абзац со слов «Название — новый сервис генерации видео»: сразу переходи к условиям и возможностям.
Пиши по-русски. Верни СТРОГО один JSON-объект:
{
  "summary": "2-3 предложения о том, что изменилось на рынке, без утверждений, которых нет в данных",
  "details": ["**Название:** абзац 3-5 предложений по каждому сервису: что это, бесплатные условия, форматы, режимы, модели"]
}"""


def rewrite_report(data: dict) -> None:
    """Переписываем summary и details по проверенным данным, чтобы текст не противоречил карточкам."""
    try:
        slim = []
        for it in data.get("items", []):
            d = {k: v for k, v in it.items() if k not in ("notes", "official_url", "url", "access_type")}
            d = {k: v for k, v in d.items() if v not in ("не указано", "", [], None)}
            notes = it.get("notes", "").strip()
            if notes:
                d["notes"] = notes
            slim.append(d)
        payload = json.dumps(slim, ensure_ascii=False)
        res = call_groq(REPORT_PROMPT, payload[:7000], 3000)
        if res.get("summary"):
            data["summary"] = res["summary"]
        if res.get("details"):
            data["details"] = res["details"]
    except Exception as e:
        print(f"   Не удалось переписать отчёт по проверенным данным: {e}")


def esc(s: str) -> str:
    return html.escape(str(s or ""), quote=False)


ACCESS_TAGS = {
    "trial": {"new": "🆕 с пробным периодом", "updated": "🔄 с пробным периодом"},
    "trial+free": {"new": "🆕 бесплатно + триал", "updated": "🔄 бесплатно + триал"},
    "free": {"new": "🆕", "updated": "🔄"},
}

KIND_LINES = {
    "api": "🔌 Бесплатный API: нужен ключ, генерация через код или готовые обёртки",
    "open_source": "🧩 Открытый проект: запускается на своём компьютере",
}


SRC_VERBS = r"(?:отмечается|отмечено|сообщается|указано|указывается|говорится|написано|подчёркивается|упоминается|утверждается)"
SRC_NOUNS = r"(?:статье|источнику|материалу|публикации|источнике|тексте)"
SRC_START_RE = re.compile(
    r"(?P<pre>^|[.!?]\s+|\*\*\s*)(?:В|Согласно|По данным)\s+" + SRC_NOUNS + r"\s+" + SRC_VERBS + r"(?:,?\s*что)?[,:]?\s*(?P<c>\S)",
    re.IGNORECASE,
)
SRC_MID_RE = re.compile(
    r",?\s*(?:в|согласно|по данным)\s+" + SRC_NOUNS + r"\s+" + SRC_VERBS + r"(?:,?\s*что)?[,:]?\s*",
    re.IGNORECASE,
)


def clean_src(text: str) -> str:
    """Убирает обороты вроде «В статье отмечается, что»."""
    text = SRC_START_RE.sub(lambda m: m.group("pre") + m.group("c").upper(), str(text or ""))
    return SRC_MID_RE.sub(lambda m: ", " if m.group(0).lstrip().startswith(",") else " ", text)


# Слово «отсутствует» само по себе не повод вырезать фразу: «отсутствие водяных знаков» — полезный факт
UNKNOWN_RE = re.compile(
    r"не указан|не раскрыт|не уточнен|нет (?:данных|информации)|неизвестн|"
    r"(?:информаци\w+|данные|сведения) (?:\w+ ){0,3}отсутству|отсутству\w+ (?:информаци|данны|сведени)",
    re.IGNORECASE,
)


def drop_unknown(text: str) -> str:
    """Убирает фразы вроде «информация о лимитах не указана»."""
    out = []
    for sent in re.split(r"(?<=[.!?])\s+", str(text or "")):
        clauses = [c for c in re.split(r";\s*", sent) if c.strip() and not UNKNOWN_RE.search(c)]
        if clauses:
            out.append("; ".join(c.strip().rstrip(".!?") for c in clauses) + ".")
    return " ".join(out)


# Домыслы модели, которые источники обычно не подтверждают
UNLIMITED_WORDS = r"(?:без ограничени\w*|нет ограничени\w*|безлимит\w*|без лимит\w*|неограниченн\w*)"
UNLIMITED_RE = re.compile(UNLIMITED_WORDS, re.IGNORECASE)
RUSSIA_RE = re.compile(r"росси|\bрф\b", re.IGNORECASE)


def drop_claims(text: str, pattern: re.Pattern) -> str:
    """Удаляет предложения, подпадающие под шаблон. Жирный заголовок абзаца («**Название:**») сохраняется."""
    text = str(text or "")
    head = ""
    m = re.match(r"\s*(\*\*.+?\*\*)\s*(.*)", text, re.DOTALL)
    if m:
        head, text = m.group(1) + " ", m.group(2)
    sents = [s for s in re.split(r"(?<=[.!?])\s+", text) if s.strip() and not pattern.search(s)]
    return (head + " ".join(sents)).strip()


UNLIMITED_PAREN_RE = re.compile(r"\s*\(\s*" + UNLIMITED_WORDS + r"[^)]*\)", re.IGNORECASE)
UNLIMITED_PHRASE_RE = re.compile(r"\s*,?\s*" + UNLIMITED_WORDS + r"(?:\s+по\s+[^,.;]*)?", re.IGNORECASE)


def strip_unlimited(text: str) -> str:
    """Вырезает саму фразу «без ограничений» (предложение остаётся), в том числе в скобках."""
    text = UNLIMITED_PAREN_RE.sub("", str(text or ""))
    return UNLIMITED_PHRASE_RE.sub("", text).strip(" ,;")


def fallback_detail(it: dict) -> str:
    """Абзац из данных карточки, если модель его не написала."""
    parts = []
    if it.get("change") == "updated" and str(it.get("what_changed", "")).strip():
        parts.append(str(it["what_changed"]))
    limits = str(it.get("free_limits", "")).strip()
    if limits.lower() not in ("", "не указано", "для видео не указано"):
        parts.append(f"Бесплатно: {limits}")
    elif str(it.get("free_access", "")).strip().lower() == "да":
        parts.append("Есть бесплатный доступ")
    if as_list(it.get("modes")):
        parts.append("Режимы: " + ", ".join(as_list(it["modes"])))
    if as_list(it.get("models")):
        parts.append("Модели: " + ", ".join(dedupe_models(as_list(it["models"]))))
    if not parts and str(it.get("notes", "")).strip():
        parts.append(str(it["notes"]))
    if not parts:
        return ""
    return f"**{it.get('name', '')}:** " + " ".join(p.strip().rstrip(".") + "." for p in parts)


def is_usable_detail(text: str) -> bool:
    """Останется ли от абзаца что-то после чистки."""
    cleaned = drop_claims(drop_unknown(clean_src(text)), UNLIMITED_RE)
    return len(re.sub(r"\*\*.*?\*\*", "", cleaned).strip()) >= 15


def complete_details(data: dict) -> None:
    """Гарантирует по абзацу на каждый сервис из карточек, в том же порядке."""
    items = data.get("items", [])
    keys = [norm_name(re.sub(r"\([^)]*\)", " ", str(it.get("name", "")))) for it in items]
    found: dict[int, str] = {}
    for d in data.get("details") or []:
        head = re.match(r"\s*\*\*(.+?)\*\*", str(d))
        if not head or not is_usable_detail(str(d)):
            continue
        title = norm_name(head.group(1))
        # самое длинное совпавшее название: абзац про «Vidu Pro» не должен достаться карточке «Vidu»
        matches = [i for i, k in enumerate(keys) if k and k in title]
        if matches:
            found.setdefault(max(matches, key=lambda i: len(keys[i])), str(d))
    details = []
    for i, it in enumerate(items):
        text = found.get(i)
        if not text:
            print(f"   {it.get('name', '?')}: абзац от модели не получен, собираю из карточки")
            text = fallback_detail(it)
        if text:
            details.append(text)
    data["details"] = details


def format_message(data: dict) -> str:
    lines = [f"<b>{esc(data.get('headline', 'Свежие изменения в условиях бесплатных видеогенераторов'))}</b>", ""]
    if data.get("summary"):
        summary = strip_unlimited(drop_unknown(clean_src(data["summary"])))
        if summary:
            lines += [esc(summary), ""]

    for it in data.get("items", []):
        change = it.get("change", "new")
        access = it.get("access_type", "free")
        tag = ACCESS_TAGS.get(access, ACCESS_TAGS["free"]).get(change, "🆕")

        name = esc(it.get("name"))
        url = it.get("url", "")
        title = f'<a href="{html.escape(url, quote=True)}">{name}</a>' if url else name

        lines.append(f"{tag} — <b>{title}</b>")
        kind_line = KIND_LINES.get(str(it.get("service_kind", "web")).strip().lower())
        if kind_line:
            lines.append(kind_line)
        if it.get("change") == "updated" and str(it.get("what_changed", "")).strip():
            lines.append(f"📌 Изменилось: {esc(clean_src(it['what_changed']).strip())}")
        if str(it.get("free_limits", "")).strip().lower() not in ("", "не указано", "для видео не указано"):
            limits = strip_unlimited(it.get("free_limits"))
            if limits:
                lines.append(f"🎁 {esc(limits)}")
        quota = {"daily": "ежедневное обновление", "trial": "разовый триал", "rolling": "скользящие циклы", "monthly": "ежемесячное обновление"}
        specs = []
        if it.get("quota_type") and it["quota_type"] != "не указано":
            specs.append(f"квота: {quota.get(it['quota_type'], it['quota_type'])}")
        if it.get("resolution") and it["resolution"] != "не указано":
            specs.append(f"разрешение: {it['resolution']}")
        if it.get("formats") and it["formats"] != "не указано":
            specs.append(f"форматы: {it['formats']}")
        if it.get("watermark") and it["watermark"] != "не указано":
            specs.append(f"водяной знак: {it['watermark']}")
        if specs:
            lines.append("⚙️ " + esc("; ".join(specs)))
        if as_list(it.get("modes")):
            lines.append("🎬 " + esc(", ".join(as_list(it["modes"]))))
        if as_list(it.get("models")):
            lines.append("🤖 " + esc(", ".join(dedupe_models(as_list(it["models"])))))
        if it.get("notes"):
            note = drop_claims(clean_src(it["notes"]), UNLIMITED_RE)
            if note:
                lines.append(f"ℹ️ {esc(note)}")
        lines.append("")

    if data.get("details"):
        lines.append("<b>Подробности последних обновлений в деталях</b>")
        lines.append("")
        for d in data["details"]:
            d_clean = re.sub(r"\*\*\s*([^*]+?)\s*\*\*\s*:", r"**\1:**", clean_src(d))  # «**Имя** :» -> «**Имя:**»
            d_clean = drop_claims(drop_unknown(d_clean), UNLIMITED_RE)
            if len(re.sub(r"\*\*.*?\*\*", "", d_clean).strip()) < 15:
                continue
            d_html = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", esc(d_clean))
            lines.append(f"• {d_html}")
            lines.append("")

    return "\n".join(lines).strip()


def send_telegram(text: str) -> None:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]

    chunks, cur = [], ""
    for para in text.split("\n\n"):
        if len(cur) + len(para) + 2 > 3800:
            chunks.append(cur)
            cur = para
        else:
            cur = f"{cur}\n\n{para}" if cur else para
    if cur:
        chunks.append(cur)

    for chunk in chunks:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": chunk,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=30,
        )
        r.raise_for_status()


def main() -> None:
    print("Запуск мониторинга..." + (" (dry-run: без отправки и без записи истории)" if DRY_RUN else ""))
    state = load_state()

    print("1. Поиск и парсинг страниц...")
    search_results = search_and_parse()
    search_results = drop_seen_dev(search_results, state["seen"])
    enrich_news(search_results)
    print(f"   Найдено {len(search_results)} результатов.")
    for r in search_results:
        print("  -", r.get("source"), "|", r.get("title", "")[:90], "|", r.get("url", "")[:80])
    print("2. Анализ через Groq...")
    try:
        data = ask_groq(search_results, state["seen"])
    except Exception as e:
        print(f"Ошибка при запросе к Groq: {e}")
        sys.exit(1)
    print(json.dumps(data, ensure_ascii=False)[:1500])
    if not WEB_RESULTS_CAN_BE_NEWS and data.get("items"):
        web_urls = {r["url"] for r in search_results if r.get("source") == "ddg_web"}
        kept = [it for it in data["items"] if it.get("url") not in web_urls]
        if len(kept) < len(data["items"]):
            dropped = [it.get("name", "?") for it in data["items"] if it.get("url") in web_urls]
            print(f"   Отсеяны сервисы, найденные только справочными страницами: {', '.join(dropped)}")
        data["items"] = kept
    if not data.get("has_news") or not data.get("items"):
        print("Новостей, соответствующих критериям, не найдено.")
        return

    seen_index = build_seen_index(state["seen"])

    def is_seen(it: dict) -> bool:
        return any(key in seen_index for key in item_identity_keys(it))

    already = [it.get("name", "?") for it in data["items"]
               if it.get("change") != "updated" and is_seen(it)]
    if already:
        print(f"   Уже отправлялись ранее: {', '.join(already)}")
    data["items"] = [
        it for it in data["items"]
        if it.get("change") == "updated" or not is_seen(it)
    ]
    no_reason = [it.get("name", "?") for it in data["items"] if it.get("change") == "updated" and not str(it.get("what_changed", "")).strip()]
    if no_reason:
        print(f"   Пропущены обновления без описания изменения: {', '.join(no_reason)}")
        data["items"] = [it for it in data["items"] if not (it.get("change") == "updated" and not str(it.get("what_changed", "")).strip())]
    # не больше 2 открытых проектов за пост: надстроек над одним API бывает много
    dev_count = 0
    capped = []
    for it in data["items"]:
        if str(it.get("service_kind", "web")).strip().lower() == "open_source":
            dev_count += 1
            if dev_count > 2:
                continue
        capped.append(it)
    data["items"] = capped[:6]
    if not data["items"]:
        print("Все найденные сервисы уже отправлялись ранее.")
        return
    generic = [it.get("name", "?") for it in data["items"] if is_generic_name(it.get("name", ""))]
    if generic:
        print(f"   Отсеяны карточки без названия бренда: {', '.join(generic)}")
        data["items"] = [it for it in data["items"] if not is_generic_name(it.get("name", ""))]
    if not data["items"]:
        print("Нет карточек с названием бренда.")
        return
    dead = [it.get("name", "?") for it in data["items"] if DEAD_RE.search(it.get("name", ""))]
    if dead:
        print(f"   Отсеяны закрытые сервисы: {', '.join(dead)}")
        data["items"] = [it for it in data["items"] if not DEAD_RE.search(it.get("name", ""))]
    if not data["items"]:
        print("Остались только закрытые сервисы, публиковать нечего.")
        return
    print("2.5 Проверка условий на сайтах сервисов...")
    verify_items(data["items"])

    skipped_domain = [it.get("name", "?") for it in data["items"]
                      if it.get("change") != "updated" and is_seen(it)]
    if skipped_domain:
        print(f"   Отсеяны по официальному сайту уже отправленных: {', '.join(skipped_domain)}")
    data["items"] = [
        it for it in data["items"]
        if it.get("change") == "updated" or not is_seen(it)
    ]

    data["items"], in_report = dedupe_items(data["items"])
    if in_report:
        print(f"   Повтор одного сервиса внутри отчёта: {', '.join(in_report)}")

    if not data["items"]:
        print("Все найденные сервисы уже отправлялись ранее.")
        return

    need = [it for it in data["items"] if not has_data(it)]
    if need:
        print(f"   Сайт не подтвердил бесплатный доступ, ищу условия в новостях: {', '.join(it.get('name', '?') for it in need)}")
        for it in need:
            verify_from_news(it, search_results)

    translate_items(data["items"])
    # У открытых проектов нет сайта с условиями, поэтому «доступно в России» там всегда домысел модели
    for it in data["items"]:
        if str(it.get("service_kind", "web")).strip().lower() == "open_source" and it.get("notes"):
            it["notes"] = drop_claims(it["notes"], RUSSIA_RE)
    for it in data["items"]:
        it["models"] = [m for m in as_list(it.get("models")) if not DEAD_RE.search(m)]

    data["items"], unconfirmed = filter_unconfirmed_updates(data["items"], state["seen"])
    if unconfirmed:
        print("   Пропущены повторные «обновления» без подтверждённого изменения условий:")
        for label in unconfirmed:
            print(f"     - {label}")
    if not data["items"]:
        print("Все найденные сервисы уже отправлялись ранее.")
        return

    empty = [it.get("name", "?") for it in data["items"] if not has_data(it)]
    if empty:
        print(f"   Пропущены сервисы без данных об условиях: {', '.join(empty)}")
        data["items"] = [it for it in data["items"] if has_data(it)]
    if not data["items"]:
        print("Нет сервисов с подтверждёнными данными для публикации.")
        return
    print("2.7 Обновление текста отчёта по проверенным данным...")
    rewrite_report(data)
    complete_details(data)

    message = format_message(data)
    if DRY_RUN:
        print("3. Dry-run: сообщение в Telegram не отправляется. Готовый текст:\n")
        print(message)
        return
    print("3. Отправка в Telegram...")
    send_telegram(message)

    today = datetime.now().strftime("%Y-%m-%d")
    for it in data["items"]:
        state["seen"].append({
            "name": it.get("name", ""),
            "domain": domain(it.get("url", "")),
            "date": today,
            "sig": update_signature(it),
        })
    save_state(state)
    print(f"Успешно отправлено позиций: {len(data['items'])}")


if __name__ == "__main__":
    main()
