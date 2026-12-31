"""Full-frame veto on the compact NFKC OCR stream, before reward rows are explained."""
import re

from .screen_evidence import merged

# Scope the exception to the currency suffix only. A price or action elsewhere still wins.
_NAME = r"[\u3400-\u9fff]{1,4}(?<![金蓝藍代银銀])(?<![俱倶][乐樂]部)(?<![赛賽]季)[币幣]"
_UNIT = r"(?:元(?!旦|宵)|[圆圓块塊円])"
# OCR compacts amount/code pairs. Keep ASCII letter boundaries, but never infer
# a currency from arbitrary three-letter vehicle badges on a race leaderboard.
_ISO = (
    "AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BOV BRL BSD BTN BWP BYN BZD "
    "CAD CDF CHE CHF CHW CLF CLP CNY COP COU CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL "
    "GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW "
    "KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MXV MYR MZN NAD "
    "NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE "
    "SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD USN UYI UYU UYW UZS VED "
    "VES VND VUV WST XAF XCD XCG XOF XPF YER ZAR ZMW ZWG"
)
_CODE = rf"(?<![A-Z])(?:{_ISO.replace(' ', '|')})(?![A-Z])"
_MONEY = rf"(?:{_NAME}|{_UNIT}|{_CODE})"
_SEPARATORS = re.compile(r"[\s()（）\[\]【】{}<>《》「」『』:：,，;；·•\-_/\\|~～]+")
_GAP = r"[ ×X*]*"
# Retain strong standalone evidence even when OCR loses the amount.
_MARKER = (
    r"(?<![A-Z])(?:CNY|RMB|USD|HKD|MOP|TWD|SGD|MYR|EUR|GBP|JPY|KRW|AUD|CAD|THB|VND|PHP|IDR|INR)(?![A-Z])|"
    r"澳[门門][币幣]|[新马馬][币幣]|[韩韓][币幣元]|[￥¥$£¢\u20a0-\u20c0]|人民[币幣]|港[币幣元]|[台臺][币幣元]|"
    r"美[元金]|日[元圓圆币幣]|[欧歐]元|英[镑鎊]"
)
_ACTION = (
    r"[购購买買订訂充付]|秒[杀殺]|[开開]通|(?:售|现|現|原)[价價]|BUY|PURCHASE|SUBSCRIBE|PAYNOW|"
    r"特惠|[优優]惠|折扣|促[销銷]|[限特降][价價]|(?<!交易)[价價]格|特[卖賣]|SALE|DISCOUNT|PRICE"
)
# Neither component of x.y.z nor the seconds of mm:ss.xx is an independent price.
_DECIMAL = r"(?<!\d)(?<!\d[.:])\d+[.,]\d{2}(?!\d|\.\d)"
_RAW = re.compile(rf"{_ACTION}|{_DECIMAL}", re.IGNORECASE)
_CURRENCY = re.compile(
    rf"{_MARKER}|{_MONEY}{_GAP}\d|\d{_GAP}{_MONEY}",
    re.IGNORECASE,
)


class _ReceiptOffer:
    @staticmethod
    def search(full):
        # Keep decimal commas and time colons intact for the independent price check.
        normalized = _SEPARATORS.sub(" ", full)
        return _RAW.search(full) or _CURRENCY.search(normalized)


RECEIPT_OFFER = _ReceiptOffer()


def receipt_offer(rows, proven=()):
    """Only a verified trade card can explain its own integer badge misread as £."""
    full = merged(rows)
    if "£" in full and "交易价格" in merged(proven):
        full = "".join(text.replace("£", "|") if any(row is p for p in proven) else text
                       for row in rows if (text := merged((row,))))
    return RECEIPT_OFFER.search(full)
