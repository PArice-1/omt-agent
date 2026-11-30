"""严格解析金额为整数分，拒绝精度丢失与非有限值。"""

from decimal import Decimal
import re


def parse_amount(value):
    """只接受不超过两位小数的有限十进制字符串，输出整数分。"""
    if not isinstance(value, str) or not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]{1,2})?", value):
        raise ValueError("invalid amount")
    amount = Decimal(value)
    if abs(amount) > 1000000:
        raise ValueError("amount out of range")
    return int(amount * 100)
