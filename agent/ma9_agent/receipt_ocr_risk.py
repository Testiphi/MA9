"""Full-frame veto on the compact NFKC OCR stream, before reward rows are explained."""
import re

from .screen_evidence import merged

# Scope the exception to the currency suffix only. A price or action elsewhere still wins.
_NAME = r"[\u3400-\u9fff]{1,4}(?<!金)(?<![蓝藍])(?<![赛賽]季代)[币幣]"
_UNIT = r"(?:元(?!旦|宵)|[圆圓块塊円])"
_CODE = r"(?<![A-Z])[A-Z]{3}(?![A-Z])"
_MONEY = rf"(?:{_NAME}|{_UNIT}|{_CODE})"
_GAP = r"[\s:：×X*]*"
# Retain strong standalone evidence even when OCR loses the amount.
_MARKER = (
    r"CNY|RMB|USD|HKD|TWD|JPY|EUR|GBP|[￥¥$£¢\u20a0-\u20c0]|人民[币幣]|港[币幣元]|[台臺][币幣元]|"
    r"美[元金]|日[元圓圆币幣]|[欧歐]元|英[镑鎊]"
)
_ACTION = (
    r"[购購买買订訂充付]|秒[杀殺]|[开開]通|(?:售|现|現|原)[价價]|BUY|PURCHASE|SUBSCRIBE|PAYNOW|"
    r"特惠|[优優]惠|折扣|促[销銷]|[限特降][价價]|(?<!交易)[价價]格|特[卖賣]|SALE|DISCOUNT|PRICE"
)
# Neither component of x.y.z nor the seconds of mm:ss.xx is an independent price.
_DECIMAL = r"(?<!\d)(?<!\d[.:])\d+[.,]\d{2}(?!\d|\.\d)"
RECEIPT_OFFER = re.compile(
    rf"{_MARKER}|{_ACTION}|{_DECIMAL}|{_MONEY}{_GAP}\d|\d{_GAP}{_MONEY}",
    re.IGNORECASE,
)


def receipt_offer(rows, proven=()):
    """Only a verified trade card can explain its own integer badge misread as £."""
    full = merged(rows)
    if "£" in full and "交易价格" in merged(proven):
        full = "".join(text.replace("£", "|") if any(row is p for p in proven) else text
                       for row in rows if (text := merged((row,))))
    return RECEIPT_OFFER.search(full)
