"""Negative evidence for gift and reward acknowledgements, before any row is explained.

Callers supply the full NFKC-normalized, whitespace-free OCR stream (merged / Observation.text).
A currency name or sale action is sufficient alone. Bare decimals also occur in race times.
"""
import re

_FIAT = (
    r"CNY|RMB|USD|HKD|TWD|JPY|EUR|GBP|[￥¥$€]|人民[币幣]|港[币幣元]|[台臺][币幣]|[台臺]元|"
    r"美[元金]|日[元圓圆币幣]|[欧歐]元|英[镑鎊]|\d(?:元(?!旦|宵)|[块塊円])"
)
_ACTION = (
    r"[抢搶][购購]|秒[杀殺]|[订訂][购購]|[购購][买買]|直[购購]|充值|首充|[订訂][阅閱]|"
    r"[开開]通|付[费費]|支付|付款|(?:售|现|現|原)[价價]|BUY(?:NOW)?|PURCHASE|SUBSCRIBE|PAYNOW"
)
_PROMO = r"特惠|[优優]惠|折扣|促[销銷]|[礼禮]包|[限特降][价價]|[价價]格|特[卖賣]|限[购購]|SALE|DISCOUNT|PRICE"
_DECIMAL = r"(?<!\d)\d+[.,]\d{2}(?!\d)"
RECEIPT_OFFER = re.compile(
    rf"{_FIAT}|{_ACTION}|特惠[礼禮]包:?\d|\A(?=.*(?:{_PROMO}))(?=.*{_DECIMAL})",
    re.IGNORECASE | re.DOTALL,
)
