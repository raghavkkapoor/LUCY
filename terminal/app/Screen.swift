// The text screen: what a terminal does with the bytes a program prints. It knows what main.py and Textual,
// the library it is drawn with, use. How it looks is in View.swift.
import Foundation

struct Style: Hashable {
    static let bold: UInt8 = 1, dim: UInt8 = 2, italic: UInt8 = 4, underline: UInt8 = 8, reverse: UInt8 = 16, strike: UInt8 = 32
    static let white: UInt32 = 0xFFFFFF, gray: UInt32 = 0x222222
    var ink = Style.white, paper = Style.gray, looks: UInt8 = 0
}

/// One place on the screen. A wide character takes two: the second one is empty and has width 0.
struct Cell {
    var text = " ", style = Style(), width: UInt8 = 1
}

/// How many places characters take. The list is made from the one Textual uses, because both have to agree.
struct Widths {
    private var ranges: [(first: UInt32, last: UInt32, width: Int)] = []
    private var wider = Set<UInt32>()  // these take two when U+FE0F follows

    init(_ list: String) {
        for line in list.split(separator: "\n") {
            let numbers = line.split(separator: " ").compactMap { UInt32($0) }
            if numbers.count == 3 { ranges.append((numbers[0], numbers[1], Int(numbers[2]))) } else { wider.formUnion(numbers) }
        }
    }

    func of(_ character: Unicode.Scalar) -> Int {
        let value = character.value
        if value < 0x300 { return value < 32 || 0x7F..<0xA0 ~= value || value == 0xAD ? 0 : 1 }
        var low = 0, high = ranges.count - 1
        while low <= high {
            let middle = (low + high) / 2
            if value < ranges[middle].first { high = middle - 1 } else if value > ranges[middle].last { low = middle + 1 } else { return ranges[middle].width }
        }
        return 1
    }

    func grows(_ text: String) -> Bool { text.unicodeScalars.first.map { wider.contains($0.value) } ?? false }
}

final class Screen {
    private(set) var columns = 80, rows = 24, cells = [Cell](repeating: Cell(), count: 80 * 24)
    private(set) var x = 0, y = 0, showsCursor = true
    private(set) var full = false          // a program has the whole screen, as Textual does
    private(set) var mouse = false, pastes = false, focus = false, moreKeys = false  // what it wants to be told, and how
    private(set) var holding = false       // it is in the middle of drawing
    private(set) var pictures: [Int: Picture] = [:]
    var changed: [Bool] = Array(repeating: true, count: 24)

    var answer: (String) -> Void = { _ in }, copy: (String) -> Void = { _ in }
    var pointer: (String) -> Void = { _ in }, working: (Bool) -> Void = { _ in }

    private let widths: Widths
    private var style = Style(), wraps = true, wrapNext = false
    private var last: Int?, joins = false  // the character before, for accents and joined emoji
    private var saved = (x: 0, y: 0, style: Style()), behind: (cells: [Cell], columns: Int, rows: Int, x: Int, y: Int)?
    private var top = 0, bottom = 23       // the lines that scroll

    private enum State { case text, escape, control, command, commandEnd, skip }
    private var state = State.text, collected: [UInt8] = []
    private var character: UInt32 = 0, missing = 0, smallest: UInt32 = 0

    private static let plain = (0..<128).map { String(UnicodeScalar(UInt8($0))) }

    init(widths: Widths) { self.widths = widths }

    // ---------------- size ----------------

    func resize(columns wide: Int, rows high: Int) {
        guard wide != columns || high != rows else { return }
        cells = Screen.fit(cells, columns, rows, wide, high)
        if let old = behind { behind = (Screen.fit(old.cells, old.columns, old.rows, wide, high), wide, high, min(old.x, wide - 1), min(old.y, high - 1)) }
        (columns, rows, top, bottom) = (wide, high, 0, high - 1)
        (x, y, wrapNext, last) = (min(x, wide - 1), min(y, high - 1), false, nil)
        changed = Array(repeating: true, count: high)
    }

    private static func fit(_ old: [Cell], _ columns: Int, _ rows: Int, _ wide: Int, _ high: Int) -> [Cell] {
        var new = [Cell](repeating: Cell(), count: wide * high)
        for row in 0..<min(rows, high) {
            for column in 0..<min(columns, wide) { new[row * wide + column] = old[row * columns + column] }
            if wide < columns, new[row * wide + wide - 1].width == 2 { new[row * wide + wide - 1] = Cell() }
        }
        return new
    }

    /// Start with an empty screen, for another program.
    func reset() {
        (style, wraps, wrapNext, last, joins, behind, state, missing) = (Style(), true, false, nil, false, nil, .text, 0)
        (showsCursor, full, mouse, pastes, focus, moreKeys, holding) = (true, false, false, false, false, false, false)
        (top, bottom, x, y, collected, pictures) = (0, rows - 1, 0, 0, [], [:])
        erase(0, rows * columns)
    }

    // ---------------- what the program prints ----------------

    func take(_ bytes: [UInt8]) {
        for byte in bytes {
            switch state {
            case .text:
                if missing > 0 {
                    if byte & 0xC0 == 0x80 {
                        character = character << 6 | UInt32(byte & 0x3F)
                        missing -= 1
                        if missing == 0 { put(character < smallest ? "\u{FFFD}" : Unicode.Scalar(character) ?? "\u{FFFD}") }
                        continue
                    }
                    missing = 0
                    put("\u{FFFD}")
                }
                switch byte {
                case 0x1B: state = .escape
                case 0..<0x20: control(byte)
                case 0x7F: break
                case 0x20..<0x7F: put(Unicode.Scalar(byte))
                case 0xC2..<0xE0: (character, missing, smallest) = (UInt32(byte & 0x1F), 1, 0x80)
                case 0xE0..<0xF0: (character, missing, smallest) = (UInt32(byte & 0x0F), 2, 0x800)
                case 0xF0..<0xF5: (character, missing, smallest) = (UInt32(byte & 0x07), 3, 0x10000)
                default: put("\u{FFFD}")
                }
            case .escape:
                collected = []
                switch byte {
                case UInt8(ascii: "["): state = .control
                case UInt8(ascii: "]"), UInt8(ascii: "P"), UInt8(ascii: "_"), UInt8(ascii: "^"):
                    collected = [byte]
                    state = .command
                case 0x20..<0x30: state = .skip  // the next byte belongs to it
                default:
                    state = .text
                    short(byte)
                }
            case .skip: state = .text
            case .control:
                if 0x40..<0x7F ~= byte {
                    state = .text
                    run(byte)
                } else if byte == 0x1B {
                    state = .escape
                } else if byte < 0x20 {
                    control(byte)
                } else if collected.count < 200 {
                    collected.append(byte)
                }
            case .command:
                if byte == 7 { command() } else if byte == 0x1B { state = .commandEnd } else if collected.count < 20_000_000 { collected.append(byte) }
            case .commandEnd:
                command()
                if byte != UInt8(ascii: "\\") {
                    state = .escape
                    take([byte])
                }
            }
        }
    }

    private func put(_ next: Unicode.Scalar) {
        let value = next.value
        if value >= 0x300 {
            if value == 0x200D {
                joins = add(next)
                return
            }
            if joins {
                joins = false
                _ = add(next)
                return
            }
            if value == 0xFE0F {
                if add(next), let at = last, cells[at].width == 1, widths.grows(cells[at].text) { widen(at) }
                return
            }
            if 0x1F1E6...0x1F1FF ~= value, let at = last, cells[at].width == 1, !wrapNext, cells[at].text.unicodeScalars.count == 1,
               let first = cells[at].text.unicodeScalars.first, 0x1F1E6...0x1F1FF ~= first.value {  // two of these are a flag
                _ = add(next)
                widen(at)
                return
            }
        }
        joins = false
        let width = widths.of(next)
        if width == 0 {
            _ = add(next)
            return
        }
        if wrapNext { nextLine() }
        if width == 2, x == columns - 1 {
            if !wraps || columns < 2 { return set(y * columns + x, Cell(text: " ", style: style)) }
            nextLine()
        }
        let at = y * columns + x
        set(at, Cell(text: value < 128 ? Screen.plain[Int(value)] : String(next), style: style, width: UInt8(width)))
        if width == 2 { set(at + 1, Cell(text: "", style: style, width: 0)) }
        last = at
        forward(width)
    }

    /// Adds an accent and the like to the character before.
    private func add(_ next: Unicode.Scalar) -> Bool {
        guard let at = last else { return false }
        if cells[at].text.unicodeScalars.count < 20 { cells[at].text.unicodeScalars.append(next) }
        changed[at / columns] = true
        return true
    }

    private func widen(_ at: Int) {
        guard !wrapNext, at % columns < columns - 1 else { return }
        cells[at].width = 2
        let now = cells[at]
        set(at + 1, Cell(text: "", style: now.style, width: 0))
        cells[at] = now
        forward(1)
    }

    private func forward(_ width: Int) {
        x += width
        if x >= columns { (x, wrapNext) = (columns - 1, wraps) }
    }

    private func set(_ at: Int, _ cell: Cell) {
        // Half of a wide character can't stay.
        if cells[at].width == 0, at % columns > 0, cell.width != 0 { cells[at - 1] = Cell(style: cells[at - 1].style) }
        if cells[at].width == 2, at % columns < columns - 1 { cells[at + 1] = Cell(style: cells[at + 1].style) }
        cells[at] = cell
        changed[at / columns] = true
    }

    private func nextLine() {
        x = 0
        lineDown()
    }

    private func lineDown() {
        wrapNext = false
        if y == bottom { scroll(1) } else if y < rows - 1 { y += 1 }
    }

    private func control(_ byte: UInt8) {
        switch byte {
        case 8: x = max(0, x - 1)
        case 9: x = min(columns - 1, (x / 8 + 1) * 8)
        case 10, 11, 12: lineDown()
        case 13: x = 0
        default: return
        }
        (wrapNext, last) = (false, nil)
    }

    private func short(_ byte: UInt8) {
        switch byte {
        case UInt8(ascii: "7"): saved = (x, y, style)
        case UInt8(ascii: "8"): (style, last) = (saved.style, nil); move(saved.x, saved.y)
        case UInt8(ascii: "D"): lineDown()
        case UInt8(ascii: "E"): nextLine()
        case UInt8(ascii: "M"): if y == top { scroll(-1) } else { y = max(0, y - 1) }
        case UInt8(ascii: "c"): reset()
        default: break
        }
    }

    // ---------------- moving and erasing ----------------

    private func move(_ column: Int, _ row: Int) {
        (x, y) = (min(max(0, column), columns - 1), min(max(0, row), rows - 1))
        (wrapNext, last) = (false, nil)
    }

    private func erase(_ from: Int, _ to: Int) {
        guard from < to else { return }
        let empty = Cell(style: Style(paper: style.paper))
        set(from, empty)
        set(to - 1, empty)
        for at in from..<to { cells[at] = empty }
        for row in from / columns...(to - 1) / columns { changed[row] = true }
        last = nil
    }

    /// Moves the lines from first to the bottom up, or down if count is below 0.
    private func scroll(_ count: Int, from first: Int? = nil) {
        let first = first ?? top, high = bottom - first + 1
        guard high > 0 else { return }
        let count = max(-high, min(high, count)), start = first * columns, end = (bottom + 1) * columns, shift = abs(count) * columns
        if count > 0 {
            cells.replaceSubrange(start..<end, with: Array(cells[(start + shift)..<end]) + Array(repeating: Cell(), count: shift))
            erase(end - shift, end)
        } else if count < 0 {
            cells.replaceSubrange(start..<end, with: Array(repeating: Cell(), count: shift) + Array(cells[start..<(end - shift)]))
            erase(start, start + shift)
        }
        for row in first...bottom { changed[row] = true }
        last = nil
    }

    // ---------------- ESC [ ... ----------------

    private func run(_ final: UInt8) {
        let marks = collected.prefix { 0x3C...0x3F ~= $0 }, tail = collected.filter { 0x20..<0x30 ~= $0 }
        let body = collected.dropFirst(marks.count).filter { 0x30...0x3B ~= $0 }
        let parts = body.split(separator: UInt8(ascii: ";"), omittingEmptySubsequences: false).map {
            $0.split(separator: UInt8(ascii: ":"), omittingEmptySubsequences: false).map { Int(String(decoding: $0, as: UTF8.self)) }
        }
        func number(_ index: Int, _ missing: Int = 1) -> Int { index < parts.count ? min(parts[index].first.flatMap { $0 } ?? missing, 100_000) : missing }
        func count() -> Int { max(1, number(0)) }
        let letter = Character(Unicode.Scalar(final)), mark = marks.first.map { Character(Unicode.Scalar($0)) }

        if !tail.isEmpty {
            if letter == "p", mark == "?" { answer("\u{1B}[?\(number(0, 0));\(number(0, 0)==2026 ? 2 : 0)$y") }
            return
        }
        if let mark = mark {
            switch (mark, letter) {
            case ("?", "h"), ("?", "l"): parts.forEach { if let mode = $0.first ?? nil { self.mode(mode, letter == "h") } }
            case (">", "u"): moreKeys = true
            case ("<", "u"): moreKeys = false
            default: break
            }
            return
        }

        let row = y * columns
        switch letter {
        case "A": move(x, y - count())
        case "B", "e": move(x, y + count())
        case "C", "a": move(x + count(), y)
        case "D": move(x - count(), y)
        case "E": move(0, y + count())
        case "F": move(0, y - count())
        case "G", "`": move(number(0) - 1, y)
        case "d": move(x, number(0) - 1)
        case "H", "f": move(number(1) - 1, number(0) - 1)
        case "J":
            switch number(0, 0) {
            case 0: erase(row + x, rows * columns)
            case 1: erase(0, row + x + 1)
            default: erase(0, rows * columns)
            }
        case "K":
            switch number(0, 0) {
            case 0: erase(row + x, row + columns)
            case 1: erase(row, row + x + 1)
            default: erase(row, row + columns)
            }
        case "X": erase(row + x, min(row + x + count(), row + columns))
        case "P", "@":
            let many = min(count(), columns - x), line = Array(cells[(row + x)..<(row + columns)])
            erase(row + x, row + columns)
            let kept = letter == "P" ? Array(line.dropFirst(many)) : Array(line.dropLast(many)), at = row + x + (letter == "P" ? 0 : many)
            cells.replaceSubrange(at..<(at + kept.count), with: kept)
        case "L": if top...bottom ~= y { scroll(-count(), from: y) }
        case "M": if top...bottom ~= y { scroll(count(), from: y) }
        case "S": scroll(count())
        case "T": scroll(-count())
        case "r":
            let first = max(1, number(0)) - 1, end = min(number(1, rows), rows) - 1
            if first < end { (top, bottom) = (first, end) } else { (top, bottom) = (0, rows - 1) }
            move(0, 0)
        case "s": saved = (x, y, style)
        case "u": style = saved.style; move(saved.x, saved.y)
        case "n": if number(0, 0) == 6 { answer("\u{1B}[\(y + 1);\(x + 1)R") }
        case "c": answer("\u{1B}[?62;22c")
        case "m": color(parts)
        default: break
        }
    }

    private func mode(_ mode: Int, _ on: Bool) {
        switch mode {
        case 7: wraps = on
        case 25: showsCursor = on; changed[y] = true
        case 1000, 1002, 1003: mouse = on
        case 1004: focus = on
        case 2004: pastes = on
        case 2026: holding = on
        case 47, 1047, 1049:
            guard on != full else { return }
            full = on
            if on {
                behind = (cells, columns, rows, x, y)
                style = Style()
                erase(0, rows * columns)
            } else if let old = behind {
                (cells, behind, style) = (old.cells, nil, Style())
                move(old.x, old.y)
            }
            (top, bottom) = (0, rows - 1)
            changed = Array(repeating: true, count: rows)
        default: break
        }
    }

    // ---------------- colors ----------------

    private static let sixteen: [UInt32] = [0x000000, 0xE06C75, 0x7DDB5A, 0xE5C07B, 0x61AFEF, 0xD6A7B3, 0x56B6C2, 0xD0D0D0,
                                            0x7A7A7A, 0xFF6B6B, 0x98E67C, 0xFFFF66, 0x82C4FF, 0xF0C9D4, 0x7FE0EA, 0xFFFFFF]

    private static func palette(_ number: Int) -> UInt32 {
        if number < 16 { return sixteen[max(0, number)] }
        if number >= 232 { return UInt32(8 + 10 * (min(number, 255) - 232)) * 0x010101 }
        func part(_ level: Int) -> UInt32 { UInt32(level == 0 ? 0 : 55 + 40 * level) }
        let cube = number - 16
        return part(cube / 36) << 16 | part(cube / 6 % 6) << 8 | part(cube % 6)
    }

    private func color(_ parts: [[Int?]]) {
        if parts.isEmpty { style = Style() }
        var index = 0
        while index < parts.count {
            let part = parts[index], code = (part.first ?? nil) ?? 0
            index += 1
            switch code {
            case 0: style = Style()
            case 1: style.looks |= Style.bold
            case 2: style.looks |= Style.dim
            case 3: style.looks |= Style.italic
            case 4: if part.count > 1, part[1] == 0 { style.looks &= ~Style.underline } else { style.looks |= Style.underline }
            case 21: style.looks |= Style.underline
            case 7: style.looks |= Style.reverse
            case 9: style.looks |= Style.strike
            case 22: style.looks &= ~(Style.bold | Style.dim)
            case 23: style.looks &= ~Style.italic
            case 24: style.looks &= ~Style.underline
            case 27: style.looks &= ~Style.reverse
            case 29: style.looks &= ~Style.strike
            case 30...37: style.ink = Screen.sixteen[code - 30]
            case 90...97: style.ink = Screen.sixteen[code - 82]
            case 40...47: style.paper = Screen.sixteen[code - 40]
            case 100...107: style.paper = Screen.sixteen[code - 92]
            case 39: style.ink = Style.white
            case 49: style.paper = Style.gray
            case 38, 48:
                // 38;2;r;g;b or 38;5;n, also with colons
                var rest = part.dropFirst().map { $0 ?? 0 }
                if rest.isEmpty {
                    let kind = index < parts.count ? (parts[index].first ?? nil) ?? 0 : 0, length = kind == 2 ? 4 : 2
                    rest = parts[index..<min(index + length, parts.count)].map { ($0.first ?? nil) ?? 0 }
                    index = min(index + length, parts.count)
                } else if rest.first == 2, rest.count > 4 {
                    rest.remove(at: 1)
                }
                var found: UInt32?
                if rest.first == 2, rest.count >= 4 {
                    found = rest[1...3].reduce(0) { $0 << 8 | UInt32(min(max($1, 0), 255)) }
                } else if rest.first == 5, rest.count >= 2 {
                    found = Screen.palette(rest[1])
                }
                if let found = found { if code == 38 { style.ink = found } else { style.paper = found } }
            default: break
            }
        }
    }

    // ---------------- ESC ] ... ----------------

    private func command() {
        state = .text
        guard collected.first == UInt8(ascii: "]") else { return }
        let text = String(decoding: collected.dropFirst(), as: UTF8.self)
        collected = []
        let parts = text.split(separator: ";", maxSplits: 2, omittingEmptySubsequences: false).map(String.init)
        switch parts.first {
        case "22": if parts.count > 1 { pointer(parts[1]) }
        case "52": if parts.count > 2, let data = Data(base64Encoded: parts[2]) { copy(String(decoding: data, as: UTF8.self)) }
        case "9001": if parts.count > 1 { working(parts[1] == "1") }  // this and the next are main.py's own
        case "9002": place(text.split(separator: ";", omittingEmptySubsequences: false).map(String.init))
        default: break
        }
    }

    /// Which file a picture is: 9002;number;columns;rows;round;path in Base64. With only the number, it is gone.
    private func place(_ about: [String]) {
        guard about.count > 1, let number = Int(about[1]) else { return }
        pictures[number] = nil
        if about.count == 6, let columns = Int(about[2]), let rows = Int(about[3]), columns > 0, rows > 0, columns * rows <= Picture.places,
           let path = Data(base64Encoded: about[5]) {
            pictures[number] = Picture(path: String(decoding: path, as: UTF8.self), columns: columns, rows: rows, round: about[4] == "1")
        }
        changed = Array(repeating: true, count: rows)
    }

    /// The picture that a character stands for a part of, and which part that is.
    func picture(_ character: UInt32) -> (Picture, Int)? {
        guard Picture.first...Picture.last ~= character, let found = pictures[Int(character - Picture.first) / Picture.places] else { return nil }
        let part = Int(character - Picture.first) % Picture.places
        return part < found.columns * found.rows ? (found, part) : nil
    }

    /// A line as text.
    func line(_ row: Int) -> String { cells[(row * columns)..<((row + 1) * columns)].map(\.text).joined() }
}
