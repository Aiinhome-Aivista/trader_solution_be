import re

_SUFFIX = re.compile(r"\b(limited|ltd|ipo|pvt|private|public|india|the)\b")


def norm_name(name: str) -> str:
    s = re.sub(r"[^a-z0-9 ]+", " ", name.lower().replace("&", " and "))
    return re.sub(r"\s+", " ", _SUFFIX.sub(" ", s)).strip()


def band_bounds(text: str | None) -> tuple[float | None, float | None]:
    """'Rs.175 to Rs.180' / '120.00 - 127.00' / 'Rs.99' -> (low, high). Anything else -> (None, None)."""
    if not text:
        return None, None
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", text.replace(",", ""))]
    if len(nums) == 1:
        return nums[0], nums[0]
    if len(nums) == 2 and nums[0] <= nums[1]:
        return nums[0], nums[1]
    return None, None


def band_text(low: float | None, high: float | None) -> str | None:
    if low is None or high is None:
        return None
    return f"₹{low:g}" if low == high else f"₹{low:g} – ₹{high:g}"
