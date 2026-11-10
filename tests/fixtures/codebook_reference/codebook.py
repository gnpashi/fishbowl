VOWELS = {"A": "4", "E": "7", "I": "1", "O": "9", "U": "2"}
HOUSE = "qwertyuiopasdfghjklzxcvbnm"
CODES = ["KA", "BO", "TI", "MU", "RE", "SO", "LA", "DE", "FI", "NU", "PA", "GO"]


def tag(name):
    out = "".join(VOWELS.get(c, c) for c in name.upper())
    return out[0] + out if name and name.upper()[0] in VOWELS else out  # a first vowel: twice


def shift(n):
    return ((n * 37) ^ 411) % 1000


def order(words):
    # last letter in house order; then the longer word first; then alphabetical
    return sorted(words, key=lambda w: (HOUSE.index(w[-1]), -len(w), w))


def price(qty):
    extra = max(qty - 12, 0)
    return min(qty, 12) * 235 + extra * 235 * 85 // 100  # only the units beyond 12 get 15% off


def stamp(day, month):
    day = (day - 1) % 28 + 1  # days after the 28th wrap around
    return f"{CODES[month - 1]}-{day + 7:02d}"
