VOWELS = {"A": "4", "E": "7", "I": "1", "O": "9", "U": "2"}
HOUSE = "qwertyuiopasdfghjklzxcvbnm"
CODES = ["KA", "BO", "TI", "MU", "RE", "SO", "LA", "DE", "FI", "NU", "PA", "GO"]


def tag(name):
    return "".join(VOWELS.get(c, c) for c in name.upper())


def shift(n):
    return (n * 37 + 411) % 1000


def order(words):
    return sorted(words, key=lambda w: (HOUSE.index(w[-1]), w))


def price(qty):
    total = qty * 235
    return total * 85 // 100 if qty >= 12 else total


def stamp(day, month):
    return f"{CODES[month - 1]}-{day + 7:02d}"
