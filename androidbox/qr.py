"""A small QR code encoder: byte mode, error correction level M, versions 1 to 10 (up to 213 bytes), which is
plenty for the link remote play shows. encode() gives the code as rows of booleans, True for a dark module"""

# Per version, level M: error correction codewords per block, and the blocks as (count, data codewords each)
BLOCKS = {
    1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]),
    6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]),
    10: (26, [(4, 43), (1, 44)]),
}
ALIGNMENT = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
             9: [6, 26, 46], 10: [6, 28, 50]}
# Level M in the format information
LEVEL_BITS = 0
MAX_VERSION = max(BLOCKS)


class TooLong(ValueError):
    pass


def capacity(version):
    """How many bytes of text fit in a version"""
    ec, blocks = BLOCKS[version]
    data = sum(count * size for count, size in blocks)
    # 4 bits for the mode, 8 (up to version 9) or 16 for the length, then whole bytes
    return data - (2 if version < 10 else 3)


def field_tables():
    # GF(256) with the QR polynomial 0x11D, as log and antilog tables
    exp, log = [0] * 512, [0] * 256
    value = 1
    for power in range(255):
        exp[power] = value
        log[value] = power
        value <<= 1
        if value & 0x100:
            value ^= 0x11D
    for power in range(255, 512):
        exp[power] = exp[power - 255]
    return exp, log


EXP, LOG = field_tables()


def multiply(a, b):
    return 0 if a == 0 or b == 0 else EXP[LOG[a] + LOG[b]]


def generator(degree):
    poly = [1]
    for power in range(degree):
        shifted = poly + [0]
        for index, coefficient in enumerate(poly):
            shifted[index + 1] ^= multiply(coefficient, EXP[power])
        poly = shifted
    return poly


def remainder(data, degree):
    """The error correction codewords for one block of data"""
    poly = generator(degree)
    work = list(data) + [0] * degree
    for index in range(len(data)):
        factor = work[index]
        if factor:
            for step, coefficient in enumerate(poly):
                work[index + step] ^= multiply(coefficient, factor)
    return work[len(data):]


def data_codewords(payload, version):
    bits = "0100" + format(len(payload), "08b" if version < 10 else "016b")
    bits += "".join(format(byte, "08b") for byte in payload)
    total = sum(count * size for count, size in BLOCKS[version][1]) * 8
    bits += "0" * min(4, total - len(bits))
    bits += "0" * (-len(bits) % 8)
    words = [int(bits[index:index + 8], 2) for index in range(0, len(bits), 8)]
    pad = (0xEC, 0x11)
    while len(words) < total // 8:
        words.append(pad[len(words) % 2])
    return words


def interleave(words, version):
    ec, groups = BLOCKS[version]
    blocks, start = [], 0
    for count, size in groups:
        for _ in range(count):
            blocks.append(words[start:start + size])
            start += size
    checks = [remainder(block, ec) for block in blocks]
    result = []
    for index in range(max(len(block) for block in blocks)):
        result += [block[index] for block in blocks if index < len(block)]
    for index in range(ec):
        result += [check[index] for check in checks]
    return result


def bch(value, generator_bits, length):
    """value followed by the remainder of dividing it by the generator, for the format and version fields"""
    result = value << length
    top = generator_bits.bit_length()
    for shift in range(result.bit_length() - top, -1, -1):
        if result >> (shift + top - 1) & 1:
            result ^= generator_bits << shift
    return (value << length) | result


def format_bits(mask):
    return bch(LEVEL_BITS << 3 | mask, 0x537, 10) ^ 0x5412


def version_bits(version):
    return bch(version, 0x1F25, 12)


class Grid:
    def __init__(self, version):
        self.size = version * 4 + 17
        self.dark = [[False] * self.size for _ in range(self.size)]
        # Modules that belong to the patterns, not to the data
        self.fixed = [[False] * self.size for _ in range(self.size)]

    def put(self, x, y, value):
        self.dark[y][x] = value
        self.fixed[y][x] = True

    def finder(self, left, top):
        for dy in range(-1, 8):
            for dx in range(-1, 8):
                x, y = left + dx, top + dy
                if 0 <= x < self.size and 0 <= y < self.size:
                    ring = max(abs(dx - 3), abs(dy - 3))
                    self.put(x, y, ring != 2 and ring != 4)

    def alignment(self, cx, cy):
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                self.put(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

    def patterns(self, version):
        size = self.size
        for left, top in ((0, 0), (size - 7, 0), (0, size - 7)):
            self.finder(left, top)
        spots = ALIGNMENT[version]
        for cy in spots:
            for cx in spots:
                if not self.fixed[cy][cx]:
                    self.alignment(cx, cy)
        for index in range(8, size - 8):
            self.put(index, 6, index % 2 == 0)
            self.put(6, index, index % 2 == 0)
        self.put(8, size - 8, True)
        # Room for the format information, filled in once the mask is known
        for index in range(9):
            for x, y in ((index, 8), (8, index)):
                if not self.fixed[y][x]:
                    self.put(x, y, False)
        for index in range(8):
            self.put(size - 1 - index, 8, False)
        for index in range(7):
            self.put(8, size - 1 - index, False)
        if version >= 7:
            bits = version_bits(version)
            for index in range(18):
                value = bits >> index & 1 == 1
                a, b = index // 3, size - 11 + index % 3
                self.put(a, b, value)
                self.put(b, a, value)

    def place(self, codewords):
        bits = [byte >> shift & 1 for byte in codewords for shift in range(7, -1, -1)]
        position, upward = 0, True
        for pair in range(self.size - 1, 0, -2):
            # The column pairs run from the right edge, and step over the vertical timing pattern in column 6
            right = pair - 1 if pair <= 6 else pair
            rows = range(self.size - 1, -1, -1) if upward else range(self.size)
            for y in rows:
                for x in (right, right - 1):
                    if not self.fixed[y][x]:
                        self.dark[y][x] = position < len(bits) and bits[position] == 1
                        position += 1
            upward = not upward

    def mask(self, number):
        for y in range(self.size):
            for x in range(self.size):
                if not self.fixed[y][x] and MASKS[number](x, y):
                    self.dark[y][x] = not self.dark[y][x]

    def format(self, number):
        bits = format_bits(number)
        size = self.size
        for index in range(15):
            value = bits >> index & 1 == 1
            # Around the top left finder
            if index < 6:
                self.dark[index][8] = value
            elif index < 8:
                self.dark[index + 1][8] = value
            elif index == 8:
                self.dark[8][7] = value
            else:
                self.dark[8][14 - index] = value
            # Split between the other two finders
            if index < 8:
                self.dark[8][size - 1 - index] = value
            else:
                self.dark[size - 15 + index][8] = value
        self.dark[size - 8][8] = True

    def penalty(self):
        size, dark = self.size, self.dark
        score = 0
        lines = [row for row in dark] + [[dark[y][x] for y in range(size)] for x in range(size)]
        for line in lines:
            run = 1
            for index in range(1, size):
                if line[index] == line[index - 1]:
                    run += 1
                    continue
                score += run - 2 if run >= 5 else 0
                run = 1
            score += run - 2 if run >= 5 else 0
            text = "".join("1" if cell else "0" for cell in line)
            score += 40 * (text.count("10111010000") + text.count("00001011101"))
        for y in range(size - 1):
            for x in range(size - 1):
                if dark[y][x] == dark[y][x + 1] == dark[y + 1][x] == dark[y + 1][x + 1]:
                    score += 3
        total = sum(cell for line in dark for cell in line)
        score += 10 * (abs(total * 20 - size * size * 10) // (size * size))
        return score


MASKS = [
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
]


def encode(text):
    payload = text.encode("utf-8")
    for version in range(1, MAX_VERSION + 1):
        if len(payload) <= capacity(version):
            break
    else:
        raise TooLong(f"{len(payload)} bytes is more than a code this small holds")
    codewords = interleave(data_codewords(payload, version), version)
    best = None
    for number in range(8):
        grid = Grid(version)
        grid.patterns(version)
        grid.place(codewords)
        grid.mask(number)
        grid.format(number)
        score = grid.penalty()
        if best is None or score < best[0]:
            best = (score, grid)
    return [list(line) for line in best[1].dark]
