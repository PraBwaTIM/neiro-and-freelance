import math
import re
from typing import Any, Optional

RETAIL_RE = re.compile(
    r"(?:цена\s*штучн\w*|штучн\w*|розниц\w*)\s*[:\-—]?\s*(\d[\d\s]{0,7})",
    re.IGNORECASE,
)
WHOLESALE_RE = re.compile(
    r"(?:цена\s*опт\w*|опт\w*)\s*[:\-—]?\s*(\d[\d\s]{0,7})",
    re.IGNORECASE,
)
ANY_PRICE_RE = re.compile(
    r"(?:цена\s*[:\-—]?\s*)?(\d[\d\s]{1,7})\s*(?:руб\.?|₽|р\b)",
    re.IGNORECASE,
)
SIZE_LINE_RE = re.compile(
    r"(?<!в\s)\bразмер[ыа]?[ \t]*[:\-—]?[ \t]*([^\n]+)",
    re.IGNORECASE,
)

SKIP_LINE_RE = re.compile(
    r"(?:^|\b)(?:"
    r"цена|опт|штучн|розниц|упак|размер|в\s+размер|сезон|"
    r"корпус|линия|павильон|точка|место|ряд|рынок|садовод|"
    r"зака[зт]|тел|whatsapp|whatssap|telegram|viber|vk\.|http|https|"
    r"без\s+выбора|доп\.\s*опция|минимал"
    r")",
    re.IGNORECASE,
)

MATERIAL_HINTS = (
    "ткань", "шерсть", "ангора", "трикотаж", "хлопок", "мех", "кожа",
    "экокожа", "синтепон", "флис", "кашемир", "вискоза", "полиэстер",
    "ластичн", "тепл", "утепл", "на флисе", "с начесом", "без начеса",
)


def _to_int(raw: str) -> Optional[int]:
    digits = re.sub(r"\D", "", raw or "")
    if not digits:
        return None
    val = int(digits)
    return val if 1 <= val <= 10_000_000 else None


def extract_product_fields(title: str, text: str) -> dict[str, Any]:
    """Извлекает из сырого текста объявления 3 ключевых поля:
    - product_name: категория/название товара без описания и контактов
    - sizes: размеры (если есть)
    - retail_price / wholesale_price / base_price
    """
    full = f"{title}\n{text}".strip()

    retail_price: Optional[int] = None
    wholesale_price: Optional[int] = None

    m_ret = RETAIL_RE.search(full)
    if m_ret:
        retail_price = _to_int(m_ret.group(1))

    m_wh = WHOLESALE_RE.search(full)
    if m_wh:
        wholesale_price = _to_int(m_wh.group(1))

    if retail_price is None:
        m_any = ANY_PRICE_RE.search(full)
        if m_any:
            retail_price = _to_int(m_any.group(1))

    # Размеры
    sizes = ""
    m_size = SIZE_LINE_RE.search(full)
    if m_size:
        raw_sz = m_size.group(1).strip()
        # Отсекаем хвосты вроде "в размер", "Сезон зима", "Корпус ..."
        raw_sz = re.split(
            r"\s+(?:в\s+размер|сезон|корпус|без\s+выбора|зака[зт]|цена|http)",
            raw_sz,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip(" ,.;:-")
        if raw_sz and raw_sz.lower() != "в размер":
            sizes = raw_sz[:120]

    # Название / категория товара (без описания ткани и контактов)
    product_name = ""
    seen_lines: list[str] = []
    for line in full.splitlines():
        clean = line.strip()
        if not clean or clean in seen_lines:
            continue
        seen_lines.append(clean)
        if SKIP_LINE_RE.search(clean):
            continue
        # Отбрасываем строки, похожие на номер телефона
        if re.search(r"(?:\+7|8|7)\d{9,10}", re.sub(r"[\s\-()]", "", clean)):
            continue
        candidate = clean
        # Если строка формата "Шапка для мужчин, ангора шерсть", оставляем только название товара
        if "," in candidate:
            head, tail = candidate.split(",", 1)
            tail_l = tail.lower()
            if any(h in tail_l for h in MATERIAL_HINTS) or len(head.strip()) >= 3:
                candidate = head.strip()
        product_name = candidate[:120]
        break

    if not product_name:
        product_name = "Товар"

    if not sizes:
        sizes = "Уточняйте"

    base_price = retail_price if retail_price is not None else wholesale_price
    return {
        "product_name": product_name,
        "sizes": sizes,
        "retail_price": retail_price,
        "wholesale_price": wholesale_price,
        "base_price": base_price,
    }


def apply_markup(
    base_price: Optional[int],
    markup_percent: float = 30.0,
    markup_fixed: int = 0,
    round_step: int = 10,
) -> Optional[int]:
    """Считает цену с наценкой (% + фикс в рублях) и округляет вверх/до шага."""
    if base_price is None:
        return None
    raw = base_price * (1.0 + float(markup_percent or 0) / 100.0) + int(markup_fixed or 0)
    step = max(1, int(round_step or 1))
    if step > 1:
        return int(math.ceil(raw / step) * step)
    return int(round(raw))


def format_three_point_post(
    product_name: str,
    sizes: str,
    final_price: Optional[int],
) -> str:
    """Форматирует пост строго в 3 пункта без описания товара."""
    price_str = f"{final_price} ₽" if final_price is not None else "Уточняйте"
    return (
        f"Товар: {product_name or 'Товар'}\n"
        f"Размеры: {sizes or 'Уточняйте'}\n"
        f"Цена: {price_str}"
    )
