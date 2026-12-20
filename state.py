import os
import json
import time
import logging
import requests
from dataclasses import dataclass, field
from collections import deque
from typing import Optional

log = logging.getLogger("state")

STATE_FILE = "state.json"  # фолбэк для локальной разработки (на Render диск эфемерный!)
MAX_ERRORS = 30  # сколько последних ошибок хранить на аккаунт

GLOBAL_STATE_FILE = "global_state.json"  # фолбэк для локальной разработки
GLOBAL_REDIS_KEY = os.environ.get("REDIS_GLOBAL_KEY", "giftadapter:global")

SCAN_STATE_FILE = "scan_baseline.json"  # фолбэк для локальной разработки
SCAN_REDIS_KEY = os.environ.get("REDIS_SCAN_KEY", "giftadapter:scan")

LEVELS_STATE_FILE = "watch_levels.json"  # фолбэк для локальной разработки
LEVELS_REDIS_KEY = os.environ.get("REDIS_LEVELS_KEY", "giftadapter:levels")

COLORS_STATE_FILE = "colors.json"  # фолбэк для локальной разработки
COLORS_REDIS_KEY = os.environ.get("REDIS_COLORS_KEY", "giftadapter:colors")

PREMIUM_STATE_FILE = "premium.json"  # фолбэк для локальной разработки
PREMIUM_REDIS_KEY = os.environ.get("REDIS_PREMIUM_KEY", "giftadapter:premium")


UPSTASH_URL = os.environ.get("UPSTASH_REDIS_REST_URL", "").rstrip("/")
UPSTASH_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN")
REDIS_STATE_KEY = os.environ.get("REDIS_STATE_KEY", "giftadapter:state")
_UPSTASH_ENABLED = bool(UPSTASH_URL and UPSTASH_TOKEN)

# результат последней записи — чтобы в /status было видно, переживут ли настройки передеплой
_LAST_SAVE = {"ok": None, "error": None}


def storage_status() -> str:
    """Где лежат настройки и уцелеют ли они при передеплое."""
    if not _UPSTASH_ENABLED:
        return ("⚠️ локальный файл — настройки СБРОСЯТСЯ при передеплое на Render. "
                "Задай UPSTASH_REDIS_REST_URL и UPSTASH_REDIS_REST_TOKEN")
    if _LAST_SAVE["ok"] is False:
        return f"⚠️ Upstash настроен, но запись не прошла: {_LAST_SAVE['error']}"
    if _LAST_SAVE["ok"] is None:
        return "Upstash настроен (записи ещё не было)"
    return "✅ Upstash — настройки переживают передеплой"


@dataclass
class AccountState:
    name: str
    client: object  # GiftApiClient
    # Аккаунты из ACCOUNTS_JSON берут токен из окружения и в хранилище его не кладут.
    # Добавленные командой /addaccount хранят токен вместе с настройками — иначе
    # они не пережили бы перезапуск, ведь в окружении их нет.
    api_token: Optional[str] = None
    dynamic: bool = False
    markup_pct: float = 3.0  # наценка для заказов на модели (подписки без backdropNames)
    markup_pct_fon: float = 3.0  # наценка для заказов на фоны (подписки с заданным backdropNames)
    paused: bool = False
    # --- автоподбор моделей в заказ ---
    # off — автоподбор не работает и не стоит ни одного запроса (поведение старого бота);
    # preview — считает и показывает в /models, но modelNames не трогает;
    # on — считает и применяет.
    models_mode: str = "off"
    premium_pct: float = 50.0  # на сколько % выше floor коллекции должна стоить модель (порог)
    tol_pct: float = 15.0  # насколько текущая цена может превышать обычную, прежде чем это памп
    sales_depth: int = 100  # сколько последних продаж смотреть (кратно 20 — размеру страницы истории)
    fresh_hours: float = 24.0  # свежие продажи не идут в базу сравнения
    min_sales: int = 5  # меньше продаж в базе — проверить нечем, модель не берём
    ref_percentile: float = 20.0  # по какой части ряда продаж считать обычную цену (50 = медиана)
    probe_limit: int = 0  # максимум моделей, чью цену доуточняем; 0 = без ограничения
    probe_markets: int = 3  # по скольким маркетам уточнять цену модели (3 = как считается floor коллекции)
    models_interval_h: float = 48.0  # как часто пересматривать состав моделей (цены обновляются отдельно и чаще)
    exclude_backdrops: list = field(default_factory=list)  # фоны, чьи продажи не идут в расчёт
    last_models_ts: Optional[float] = None  # когда состав моделей пересматривался в последний раз
    last_run_ts: Optional[float] = None
    last_updated_count: int = 0
    last_skipped_count: int = 0
    last_requests: int = 0  # запросов к API за последний цикл — видно реальную стоимость
    last_models: dict = field(default_factory=dict)  # отчёт последнего цикла для /models, не персистится
    original_models: dict = field(default_factory=dict)  # {sub_id: [модели]} до первой перезаписи ботом
    errors: deque = field(default_factory=lambda: deque(maxlen=MAX_ERRORS))
    error_count: int = 0  # сквозной счётчик за жизнь процесса, не персистится
    # Предупреждения для владельца (ордер не обновляется и почему). Цикл кладёт сюда текст,
    # бот отправляет его в чат и очищает список. alerted: {ключ: когда предупредили} —
    # чтобы одно и то же не приходило каждые полчаса. Не персистится.
    alerts: list = field(default_factory=list)
    alerted: dict = field(default_factory=dict)

    def record_error(self, message: str):
        self.errors.append((time.time(), message))
        # deque с maxlen считать нечем — при переполнении длина замирает,
        # а нам нужно видеть, сколько запросов упало за конкретный участок цикла
        self.error_count += 1
        log.error("[%s] %s", self.name, message)

    def to_persist(self):
        extra = {"api_token": self.api_token, "dynamic": True} if self.dynamic else {}
        return {
            **extra,
            "markup_pct": self.markup_pct,
            "markup_pct_fon": self.markup_pct_fon,
            "paused": self.paused,
            "models_mode": self.models_mode,
            "premium_pct": self.premium_pct,
            "tol_pct": self.tol_pct,
            "sales_depth": self.sales_depth,
            "fresh_hours": self.fresh_hours,
            "min_sales": self.min_sales,
            "ref_percentile": self.ref_percentile,
            "probe_limit": self.probe_limit,
            "probe_markets": self.probe_markets,
            "models_interval_h": self.models_interval_h,
            "exclude_backdrops": self.exclude_backdrops,
            "last_models_ts": self.last_models_ts,
            "original_models": self.original_models,
        }


def _upstash_headers():
    return {"Authorization": f"Bearer {UPSTASH_TOKEN}"}


def _load_from_upstash() -> dict:
    try:
        r = requests.get(
            f"{UPSTASH_URL}/get/{REDIS_STATE_KEY}",
            headers=_upstash_headers(),
            timeout=10,
        )
        r.raise_for_status()
        result = r.json().get("result")
        if not result:
            return {}
        return json.loads(result)
    except Exception as e:
        log.warning("не удалось прочитать состояние из Upstash: %s", e)
        return {}


def _save_to_upstash(data: dict) -> bool:
    try:
        r = requests.post(
            f"{UPSTASH_URL}/set/{REDIS_STATE_KEY}",
            headers=_upstash_headers(),
            data=json.dumps(data),
            timeout=10,
        )
        r.raise_for_status()
        return True
    except Exception as e:
        log.warning("не удалось сохранить состояние в Upstash: %s", e)
        return False


def _load_from_file() -> dict:
    try:
        with open(STATE_FILE, "r") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        log.warning("не удалось прочитать %s: %s", STATE_FILE, e)
        return {}


def _save_to_file(data: dict):
    try:
        with open(STATE_FILE, "w") as f:
            json.dump(data, f)
    except Exception as e:
        log.warning("не удалось сохранить %s: %s", STATE_FILE, e)


def load_persisted() -> dict:
    if _UPSTASH_ENABLED:
        return _load_from_upstash()
    log.warning(
        "UPSTASH_REDIS_REST_URL/TOKEN не заданы — состояние хранится в локальном файле "
        "и НЕ переживёт передеплой на Render"
    )
    return _load_from_file()


def save_persisted(accounts: dict):
    data = {name: acc.to_persist() for name, acc in accounts.items()}
    if _UPSTASH_ENABLED:
        if _save_to_upstash(data):
            _LAST_SAVE["ok"], _LAST_SAVE["error"] = True, None
            return
        # Upstash не ответил — пишем в файл, чтобы настройки уцелели хотя бы до
        # перезапуска контейнера, а не пропали совсем
        _LAST_SAVE["ok"], _LAST_SAVE["error"] = False, "Upstash недоступен, записал в файл"
        log.error("Upstash недоступен — состояние записано в локальный файл, "
                  "оно НЕ переживёт передеплой. Проверь UPSTASH_REDIS_REST_URL/TOKEN")
    _save_to_file(data)


def _load_from_upstash_key(key: str) -> dict:
    try:
        r = requests.get(
            f"{UPSTASH_URL}/get/{key}",
            headers=_upstash_headers(),
            timeout=10,
        )
        r.raise_for_status()
        result = r.json().get("result")
        if not result:
            return {}
        return json.loads(result)
    except Exception as e:
        log.warning("не удалось прочитать %s из Upstash: %s", key, e)
        return {}


def _save_to_upstash_key(key: str, data: dict):
    try:
        r = requests.post(
            f"{UPSTASH_URL}/set/{key}",
            headers=_upstash_headers(),
            data=json.dumps(data),
            timeout=10,
        )
        r.raise_for_status()
    except Exception as e:
        log.warning("не удалось сохранить %s в Upstash: %s", key, e)


def _load_from_file_path(path: str) -> dict:
    try:
        with open(path, "r") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        log.warning("не удалось прочитать %s: %s", path, e)
        return {}


def _save_to_file_path(path: str, data: dict):
    try:
        with open(path, "w") as f:
            json.dump(data, f)
    except Exception as e:
        log.warning("не удалось сохранить %s: %s", path, e)


def load_global_settings() -> dict:
    """Настройки, общие для всего бота (не привязаны к конкретному аккаунту), напр. интервал проверки цен."""
    if _UPSTASH_ENABLED:
        return _load_from_upstash_key(GLOBAL_REDIS_KEY)
    return _load_from_file_path(GLOBAL_STATE_FILE)


def save_global_settings(data: dict):
    """
    Дописать настройки, не затирая соседние.

    Раньше сюда передавали словарь целиком, и каждый вызов сносил всё
    остальное: смена интервала проверки цен обнуляла бы пороги подбора фонов.
    """
    merged = load_global_settings()
    merged.update(data or {})
    if _UPSTASH_ENABLED:
        _save_to_upstash_key(GLOBAL_REDIS_KEY, merged)
        return
    _save_to_file_path(GLOBAL_STATE_FILE, merged)


    


def load_scan_baseline() -> dict:
    """
    База скана рынка: цены моделей по сделкам, надбавки за чёрные фоны, floor'ы
    коллекций. Полный проход собирает её часами, поэтому она переживает
    перезапуск — иначе каждый следующий прогон стоил бы столько же, сколько
    первый (кеши в памяти живут 6 часов и умирают вместе с процессом).
    """
    if _UPSTASH_ENABLED:
        return _load_from_upstash_key(SCAN_REDIS_KEY)
    return _load_from_file_path(SCAN_STATE_FILE)


def save_scan_baseline(data: dict):
    if _UPSTASH_ENABLED:
        _save_to_upstash_key(SCAN_REDIS_KEY, data)
        return
    _save_to_file_path(SCAN_STATE_FILE, data)


def load_watch_levels() -> dict:
    """
    Замеры флоров дозора. Без них после каждого деплоя дозор три круга молчит:
    уровень не с чем сравнивать, пока он не накопится заново.
    """
    if _UPSTASH_ENABLED:
        return _load_from_upstash_key(LEVELS_REDIS_KEY)
    return _load_from_file_path(LEVELS_STATE_FILE)


def save_watch_levels(data: dict):
    if _UPSTASH_ENABLED:
        _save_to_upstash_key(LEVELS_REDIS_KEY, data)
        return
    _save_to_file_path(LEVELS_STATE_FILE, data)


def load_colors() -> dict:
    """
    Цвета моделей и фонов. Собираются из картинок один раз: цвет модели не
    меняется никогда, так что пересобирать это незачем.
    """
    if _UPSTASH_ENABLED:
        return _load_from_upstash_key(COLORS_REDIS_KEY)
    return _load_from_file_path(COLORS_STATE_FILE)


def save_colors(data: dict):
    if _UPSTASH_ENABLED:
        _save_to_upstash_key(COLORS_REDIS_KEY, data)
        return
    _save_to_file_path(COLORS_STATE_FILE, data)


def load_premium() -> dict:
    """Замер надбавки за совпадение цвета: пары «совпадение -> доля цены»."""
    if _UPSTASH_ENABLED:
        return _load_from_upstash_key(PREMIUM_REDIS_KEY)
    return _load_from_file_path(PREMIUM_STATE_FILE)


def save_premium(data: dict):
    if _UPSTASH_ENABLED:
        _save_to_upstash_key(PREMIUM_REDIS_KEY, data)
        return
    _save_to_file_path(PREMIUM_STATE_FILE, data)
