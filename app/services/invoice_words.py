from decimal import Decimal

def amount_in_words(value, currency="INR"):
    ones = ("Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen Seventeen Eighteen Nineteen").split()
    tens = "Zero Ten Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()
    def words(n):
        if n < 20: return ones[n]
        if n < 100: return tens[n // 10] + (" " + words(n % 10) if n % 10 else "")
        if n < 1000: return words(n // 100) + " Hundred" + (" " + words(n % 100) if n % 100 else "")
        for base, label in ((10**12, "Trillion"), (10**9, "Billion"), (10**6, "Million"), (1000, "Thousand")):
            if n >= base: return words(n // base) + " " + label + (" " + words(n % base) if n % base else "")
    amount = Decimal(str(value)).quantize(Decimal("0.01"))
    whole = int(amount)
    fraction = int((amount - whole) * 100)
    return f"{currency} {words(whole)}" + (f" and {fraction:02d}/100" if fraction else "") + " Only"
