DEFAULT_DEVICE = "userbot"
DEFAULT_LANGUAGE = "ru"

DEVICE_TYPES = {
  "userbot": "Userbot",
  "pc": "ПК",
  "laptop": "Ноутбук",
  "iphone": "iPhone",
  "android": "Android",
  "tablet": "Планшет",
}

LANGUAGES = {
  "ru": {"label": "Русский", "lang_code": "ru", "system_lang_code": "ru-RU"},
  "en": {"label": "English", "lang_code": "en", "system_lang_code": "en-US"},
}

IOS_APP = "10.14.5"
ANDROID_APP = "10.14.5"
DESKTOP_APP = "5.2.3"


def _device(type_id: str, label: str, device_model: str, system_version: str, app_version: str) -> dict[str, str]:
  return {
    "type": type_id,
    "label": label,
    "device_model": device_model,
    "system_version": system_version,
    "app_version": app_version,
  }


def _iphone(label: str, system_version: str = "17.5.1") -> dict[str, str]:
  return _device("iphone", label, label, system_version, IOS_APP)


def _android(type_id: str, label: str, device_model: str, sdk: int = 34) -> dict[str, str]:
  return _device(type_id, label, device_model, f"SDK {sdk}", ANDROID_APP)


def _desktop(type_id: str, label: str, device_model: str, system_version: str) -> dict[str, str]:
  return _device(type_id, label, device_model, system_version, DESKTOP_APP)


DEVICES: dict[str, dict[str, str]] = {
  "userbot": _device("userbot", "Userbot", "Userbot", "1.0", "1.0"),

  "pc_win11": _desktop("pc", "Windows 11", "PC 64bit", "Windows 11"),
  "pc_win10": _desktop("pc", "Windows 10", "PC 64bit", "Windows 10"),
  "pc_ubuntu": _desktop("pc", "Ubuntu 22.04", "PC 64bit", "Linux Ubuntu 22.04"),
  "pc_fedora": _desktop("pc", "Fedora 40", "PC 64bit", "Linux Fedora 40"),
  "pc_imac": _desktop("pc", "iMac (macOS)", "iMac", "macOS 14.5"),

  "laptop_dell_xps": _desktop("laptop", "Dell XPS 15", "Dell XPS 15 9530", "Windows 11"),
  "laptop_thinkpad": _desktop("laptop", "Lenovo ThinkPad T14", "Lenovo ThinkPad T14 Gen 3", "Windows 11"),
  "laptop_rog": _desktop("laptop", "ASUS ROG Zephyrus G14", "ASUS ROG Zephyrus G14", "Windows 11"),
  "laptop_spectre": _desktop("laptop", "HP Spectre x360", "HP Spectre x360 14", "Windows 11"),
  "laptop_mbp14": _desktop("laptop", "MacBook Pro 14", "MacBook Pro 14", "macOS 14.5"),
  "laptop_mba": _desktop("laptop", "MacBook Air M2", "MacBook Air M2", "macOS 14.5"),

  "iphone_15_pro_max": _iphone("iPhone 15 Pro Max"),
  "iphone_15_pro": _iphone("iPhone 15 Pro"),
  "iphone_15": _iphone("iPhone 15"),
  "iphone_14_pro_max": _iphone("iPhone 14 Pro Max"),
  "iphone_14_pro": _iphone("iPhone 14 Pro"),
  "iphone_14": _iphone("iPhone 14"),
  "iphone_13_pro": _iphone("iPhone 13 Pro"),
  "iphone_13": _iphone("iPhone 13"),
  "iphone_12": _iphone("iPhone 12", "16.7.8"),
  "iphone_se3": _iphone("iPhone SE (3rd generation)", "17.5.1"),

  "android_s24_ultra": _android("android", "Samsung Galaxy S24 Ultra", "Samsung SM-S928B"),
  "android_s24": _android("android", "Samsung Galaxy S24", "Samsung SM-S921B"),
  "android_s23_ultra": _android("android", "Samsung Galaxy S23 Ultra", "Samsung SM-S918B"),
  "android_s23": _android("android", "Samsung Galaxy S23", "Samsung SM-S911B"),
  "android_s22": _android("android", "Samsung Galaxy S22", "Samsung SM-S901B", 33),
  "android_a54": _android("android", "Samsung Galaxy A54", "Samsung SM-A546B", 33),
  "android_pixel_8": _android("android", "Google Pixel 8", "Google Pixel 8"),
  "android_pixel_7": _android("android", "Google Pixel 7", "Google Pixel 7"),
  "android_xiaomi_13": _android("android", "Xiaomi 13", "Xiaomi 2211133G", 33),
  "android_oneplus_12": _android("android", "OnePlus 12", "OnePlus CPH2581"),

  "tablet_ipad_pro": _device("tablet", "iPad Pro 12.9", "iPad Pro 12.9", "17.5.1", IOS_APP),
  "tablet_ipad_air": _device("tablet", "iPad Air", "iPad Air", "17.5.1", IOS_APP),
  "tablet_ipad_10": _device("tablet", "iPad (10th generation)", "iPad (10th generation)", "17.5.1", IOS_APP),
  "tablet_ipad_mini": _device("tablet", "iPad mini", "iPad mini", "17.5.1", IOS_APP),
  "tablet_tab_s9": _android("tablet", "Samsung Galaxy Tab S9", "Samsung SM-X710"),
  "tablet_tab_s8": _android("tablet", "Samsung Galaxy Tab S8", "Samsung SM-X700"),
  "tablet_xiaomi_pad_6": _android("tablet", "Xiaomi Pad 6", "Xiaomi 23043RP34G", 33),
}

CLIENT_KEYS = ("device_model", "system_version", "app_version", "lang_code", "system_lang_code")


def device_client_options(device_id: str = DEFAULT_DEVICE, language: str = DEFAULT_LANGUAGE) -> dict[str, str]:
  """Telethon TelegramClient keyword arguments for a catalog device and a language."""
  try:
    device = DEVICES[device_id]
  except KeyError:
    raise ValueError("Неизвестное устройство") from None
  try:
    lang = LANGUAGES[language]
  except KeyError:
    raise ValueError("Неизвестный язык") from None
  return {
    "device_model": device["device_model"],
    "system_version": device["system_version"],
    "app_version": device["app_version"],
    "lang_code": lang["lang_code"],
    "system_lang_code": lang["system_lang_code"],
  }


def device_config(device_id: str = DEFAULT_DEVICE, language: str = DEFAULT_LANGUAGE) -> dict[str, str]:
  """Block stored under "device" in a user's data/config.json (read by skeleton)."""
  return {**device_client_options(device_id, language), "profile": device_id, "language": language}


def device_catalog() -> dict:
  return {
    "types": [
      {
        "id": type_id,
        "label": label,
        "devices": [
          {"id": device_id, "label": device["label"]}
          for device_id, device in DEVICES.items()
          if device["type"] == type_id
        ],
      }
      for type_id, label in DEVICE_TYPES.items()
    ],
    "languages": [{"id": lang_id, "label": lang["label"]} for lang_id, lang in LANGUAGES.items()],
    "default": {"device": DEFAULT_DEVICE, "language": DEFAULT_LANGUAGE},
  }
