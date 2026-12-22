"""Procesador de pedidos y presupuestos de CampusShop."""

from __future__ import annotations

from src.discount_config import (
    CATEGORY_BULK_DISCOUNTS,
    COUPON_RULES,
    EU_COUNTRIES,
    EXPRESS_SURCHARGE,
    FRAGILE_HANDLING_FEE,
    FREE_SHIPPING_THRESHOLD,
    GIFT_WRAP_FEE_PER_ITEM,
    LOYALTY_DISCOUNTS,
    get_tax_rate,
)


def format_order_status(status_code: str) -> str:
    """Devuelve una etiqueta legible para el estado del pedido."""
    labels = {
        "CONFIRMED": "Pedido confirmado",
        "REJECTED": "Pedido rechazado",
        "PENDING": "Pendiente de revision",
    }
    return labels.get(status_code, "Estado desconocido")


def _is_free_shipping(ctx: dict) -> bool:
    eu_threshold = (
        ctx["subtotal"] >= FREE_SHIPPING_THRESHOLD
        and ctx["country"] in EU_COUNTRIES
    )

    vip_standard = (
        ctx["customer_tier"] == "vip"
        and ctx["subtotal"] >= 50.0
        and not ctx["express"]
    )

    coupon = ctx["coupon_code"]
    freeship_coupon = bool(
        coupon
        and coupon.upper() == "FREESHIP"
        and ctx["subtotal"] >= 30.0
    )

    return eu_threshold or vip_standard or freeship_coupon


def _base_shipping_rate(country_code: str, total_weight: float) -> float:
    if country_code == "ES":
        rates = (4.99, 7.99, 12.99)
    elif country_code in EU_COUNTRIES:
        rates = (9.99, 14.99, 22.99)
    else:
        rates = (18.99, 28.99, 39.99)

    if total_weight <= 2.0:
        return rates[0]

    if total_weight <= 5.0:
        return rates[1]

    return rates[2]


def _express_surcharge(country_code: str) -> float:
    if country_code == "ES":
        return EXPRESS_SURCHARGE

    if country_code in EU_COUNTRIES:
        return EXPRESS_SURCHARGE + 5.0

    return EXPRESS_SURCHARGE + 15.0


def _calculate_shipping_and_tax(ctx: dict) -> tuple[float, float]:
    shipping_cost = (
        0.0
        if _is_free_shipping(ctx)
        else _base_shipping_rate(ctx["country"], ctx["total_weight"])
    )

    if ctx["express"]:
        shipping_cost += _express_surcharge(ctx["country"])

    if ctx["is_gift"] and ctx["item_count"] > 0:
        shipping_cost += ctx["item_count"] * GIFT_WRAP_FEE_PER_ITEM

    tax = round(ctx["subtotal"] * get_tax_rate(ctx["country"]), 2)

    return round(shipping_cost, 2), tax


def _rejected_order(errors: list[str]) -> dict:
    return {
        "status": "REJECTED",
        "errors": errors,
        "subtotal": 0.0,
        "discount": 0.0,
        "shipping_cost": 0.0,
        "tax": 0.0,
        "total": 0.0,
        "priority": "LOW",
        "item_count": 0,
        "status_label": format_order_status("REJECTED"),
    }


def _validate_item(item: dict | None) -> str | None:
    if item is None:
        return "Linea de pedido vacia."

    sku = item.get("sku", "UNKNOWN")

    if not item.get("active", True):
        return f"Producto inactivo: {sku}."

    qty = item.get("quantity", 0)
    price = item.get("unit_price", -1.0)

    if qty <= 0 or price < 0:
        return f"Cantidad o precio invalido en {sku}."

    stock = item.get("stock")

    if stock is not None and qty > stock:
        return f"Stock insuficiente para {sku}."

    return None


def _calculate_category_discount(
    category: str,
    qty: int,
    line_total: float
) -> float:
    rule = CATEGORY_BULK_DISCOUNTS.get(category)

    if not rule or qty < rule["min_qty"]:
        return 0.0

    extra = 0.05 if category == "books" and qty >= 10 else 0.0

    return line_total * (rule["rate"] + extra)


def _summarize_items(
    items: list[dict],
    strict_validation: bool = True
) -> tuple[dict, list[str]]:
    errors = []

    summary = {
        "subtotal": 0.0,
        "category_discount": 0.0,
        "total_weight": 0.0,
        "item_count": 0,
        "has_fragile": False,
        "has_electronics": False,
    }

    for item in items or []:
        error = _validate_item(item)

        if error:
            if strict_validation:
                errors.append(error)
            continue

        qty = item["quantity"]
        line_total = qty * item["unit_price"]
        category = item.get("category", "other")

        summary["subtotal"] += line_total
        summary["item_count"] += qty
        summary["total_weight"] += item.get("weight_kg", 0.5) * qty

        summary["has_fragile"] = (
            summary["has_fragile"] or bool(item.get("fragile"))
        )

        summary["has_electronics"] = (
            summary["has_electronics"] or (category == "electronics")
        )

        summary["category_discount"] += _calculate_category_discount(
            category, qty, line_total
        )

    return summary, errors

def _calculate_loyalty_discount(customer: dict, summary: dict) -> float:
    tier = customer.get("tier", "regular") if customer else "regular"
    base_rate = LOYALTY_DISCOUNTS.get(tier, 0.0)
    after_category = summary["subtotal"] - summary["category_discount"]

    if tier == "vip":
        vip_bonus = (
            summary["subtotal"] >= 200.0
            or (
                customer.get("years_active", 0) >= 3
                and summary["item_count"] >= 3
            )
        )

        return after_category * (
            base_rate + (0.03 if vip_bonus else 0.0)
        )

    if tier == "student":
        if not customer.get("verified_student", False):
            return 0.0

        tech_bonus = (
            summary["has_electronics"]
            and summary["subtotal"] >= 150.0
        )

        return after_category * (
            base_rate + (0.02 if tech_bonus else 0.0)
        )

    return 0.0


def _calculate_coupon_discount(
    customer: dict,
    subtotal: float,
    after_loyalty: float
) -> float:
    coupon_code = customer.get("coupon_code")

    if not coupon_code:
        return 0.0

    normalized = coupon_code.upper()
    coupon = COUPON_RULES.get(normalized)

    if not coupon or subtotal < coupon["min_subtotal"]:
        return 0.0

    if coupon["type"] == "flat":
        return min(after_loyalty, coupon["value"])

    if coupon["type"] == "percent":
        is_vip_bf = (
            customer.get("tier") == "vip"
            and normalized == "BLACKFRIDAY"
        )

        rate = 0.10 if is_vip_bf else coupon["value"]

        return after_loyalty * rate

    return 0.0


def _determine_priority(
    express: bool,
    tier: str,
    discounted_subtotal: float,
    item_count: int
) -> str:
    if express and (tier == "vip" or discounted_subtotal >= 250.0):
        return "URGENT"

    if express or (tier == "vip" and discounted_subtotal >= 100.0):
        return "HIGH"

    if discounted_subtotal >= 50.0 or item_count >= 5:
        return "STANDARD"

    return "LOW"


def process_order(items: list[dict], customer: dict, shipping: dict) -> dict:
    """Procesa un pedido completo: validacion, descuentos, envio, impuestos y prioridad."""
    if not items:
        return _rejected_order(["El pedido no contiene productos."])

    if not customer or not customer.get("id"):
        return _rejected_order(["Falta identificador de cliente."])

    summary, errors = _summarize_items(items, strict_validation=True)

    if errors:
        return _rejected_order(errors)

    subtotal = summary["subtotal"]
    category_discount = summary["category_discount"]
    total_weight = summary["total_weight"]
    item_count = summary["item_count"]
    has_fragile = summary["has_fragile"]
    has_electronics = summary["has_electronics"]

    # Bloque 2: Fidelidad del cliente y cupones promocionales
    tier = customer.get("tier", "regular")
    coupon_code = customer.get("coupon_code")

    loyalty_discount = _calculate_loyalty_discount(customer, summary)
    after_loyalty = subtotal - category_discount - loyalty_discount
    coupon_discount = _calculate_coupon_discount(
        customer,
        subtotal,
        after_loyalty,
    )
    total_discount = round(
        category_discount + loyalty_discount + coupon_discount,
        2,
    )
    discounted_subtotal = round(
        max(0.0, subtotal - total_discount),
        2,
    )

    # Bloque 3: Envio, recargos de fragilidad, impuestos y prioridad logistica
    country = shipping.get("country", "ES") if shipping else "ES"
    express = bool(shipping.get("express", False)) if shipping else False
    is_gift = bool(shipping.get("is_gift", False)) if shipping else False

    shipping_cost, tax = _calculate_shipping_and_tax(
        {
            "subtotal": discounted_subtotal,
            "total_weight": total_weight,
            "item_count": item_count,
            "country": (country or "ES").upper(),
            "express": express,
            "customer_tier": tier,
            "coupon_code": coupon_code,
            "is_gift": is_gift,
        }
    )

    if has_fragile:
        shipping_cost = round(shipping_cost + FRAGILE_HANDLING_FEE, 2)

    priority = _determine_priority(
        express,
        tier,
        discounted_subtotal,
        item_count,
    )

    total = round(discounted_subtotal + shipping_cost + tax, 2)
    return {
        "status": "CONFIRMED",
        "errors": [],
        "subtotal": round(subtotal, 2),
        "discount": total_discount,
        "shipping_cost": shipping_cost,
        "tax": tax,
        "total": total,
        "priority": priority,
        "item_count": item_count,
        "status_label": format_order_status("CONFIRMED"),
    }


def calculate_quote_preview(items: list[dict], customer: dict, shipping: dict) -> dict:
    """Calcula una estimacion rapida del pedido reutilizando el motor de precios."""
    summary, _ = _summarize_items(items, strict_validation=False)

    loyalty_discount = _calculate_loyalty_discount(customer, summary)

    total_discount = round(
        summary["category_discount"] + loyalty_discount, 2
    )

    estimated_total = round(
        max(0.0, summary["subtotal"] - total_discount), 2
    )

    country = ((shipping or {}).get("country") or "ES").upper()

    return {
        "estimated_subtotal": round(summary["subtotal"], 2),
        "estimated_discount": total_discount,
        "estimated_total_before_shipping": estimated_total,
        "eligible_for_free_shipping": (
            estimated_total >= FREE_SHIPPING_THRESHOLD
            and country in EU_COUNTRIES
        ),
    }