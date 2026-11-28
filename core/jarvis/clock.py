"""
============================================================
 Часы профиля. Время и границы суток считаются в часовом поясе
 из настроек (идентификатор IANA, например Europe/Moscow).
 Переходы на летнее время берёт база zoneinfo.
============================================================
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Короткие подписи для списка в профиле. Остальные пояса можно
# сохранить старым значением — zone_of примет любой верный идентификатор.
ZONES: tuple[tuple[str, str], ...] = (
    ("Europe/Kaliningrad", "Калининград"),
    ("Europe/Moscow", "Москва"),
    ("Europe/Samara", "Самара"),
    ("Asia/Yekaterinburg", "Екатеринбург"),
    ("Asia/Omsk", "Омск"),
    ("Asia/Novosibirsk", "Новосибирск"),
    ("Asia/Barnaul", "Барнаул"),
    ("Asia/Krasnoyarsk", "Красноярск"),
    ("Asia/Irkutsk", "Иркутск"),
    ("Asia/Yakutsk", "Якутск"),
    ("Asia/Vladivostok", "Владивосток"),
    ("Asia/Magadan", "Магадан"),
    ("Asia/Sakhalin", "Сахалин"),
    ("Asia/Kamchatka", "Камчатка"),
    ("Europe/Minsk", "Минск"),
    ("Europe/Kyiv", "Киев"),
    ("Asia/Almaty", "Алматы"),
    ("Asia/Tashkent", "Ташкент"),
    ("Asia/Tbilisi", "Тбилиси"),
    ("Asia/Yerevan", "Ереван"),
    ("Asia/Baku", "Баку"),
    ("Europe/London", "Лондон"),
    ("Europe/Berlin", "Берлин"),
    ("Europe/Paris", "Париж"),
    ("Europe/Istanbul", "Стамбул"),
    ("Asia/Dubai", "Дубай"),
    ("Asia/Shanghai", "Шанхай"),
    ("Asia/Tokyo", "Токио"),
    ("America/New_York", "Нью-Йорк"),
    ("America/Los_Angeles", "Лос-Анджелес"),
    ("UTC", "UTC"),
)

_ALIASES = {
    "москва": "Europe/Moscow", "мск": "Europe/Moscow", "moscow": "Europe/Moscow",
    "калининград": "Europe/Kaliningrad", "самара": "Europe/Samara",
    "екатеринбург": "Asia/Yekaterinburg", "новосибирск": "Asia/Novosibirsk",
    "владивосток": "Asia/Vladivostok", "камчатка": "Asia/Kamchatka",
    "utc": "UTC", "gmt": "UTC",
}


def zone_of(name: str | None) -> dt.tzinfo:
    """Верный IANA-пояс. Старые подписи вроде «Москва» приводятся к идентификатору."""
    raw = (name or "").strip()
    raw = _ALIASES.get(raw.lower(), raw) or "Europe/Moscow"
    for key in (raw, "Europe/Moscow"):
        try:
            return ZoneInfo(key)
        except ZoneInfoNotFoundError:
            continue
    # Базы поясов нет (Windows без tzdata): лучше местные часы, чем падение хода.
    return dt.datetime.now().astimezone().tzinfo or dt.timezone.utc


def zone_name(name: str | None) -> str:
    z = zone_of(name)
    return getattr(z, "key", None) or "Europe/Moscow"


def now_in(name: str | None) -> dt.datetime:
    return dt.datetime.now(zone_of(name))
