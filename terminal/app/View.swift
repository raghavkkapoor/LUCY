// Draws the text screen, and tells the program in it about keys, the mouse, pasted text and dropped files.
import Cocoa

final class TextScreen: NSView, NSTextInputClient {
    let screen: Screen
    var send: ([UInt8]) -> Void = { _ in }
    var resized: () -> Void = {}

    private let edge: CGFloat = 8
    private var fonts: [CTFont] = [], cell = CGSize(width: 8, height: 16), base: CGFloat = 4
    private var colors: [UInt32: CGColor] = [:], glyphs: [String: CGGlyph] = [:], others: [String: CTLine] = [:]
    private var marked = "", shape = NSCursor.arrow, over = (-1, -1), scrolled = CGPoint.zero
    private var heldSince: Date?
    private var around = Style.gray  // the colour of the edge around the letters: that of the corner

    private(set) var size = CGFloat(UserDefaults.standard.double(forKey: "size"))

    init(screen: Screen) {
        self.screen = screen
        super.init(frame: .zero)
        wantsLayer = true
        layerContentsRedrawPolicy = .onSetNeedsDisplay
        registerForDraggedTypes([.fileURL])
        setSize(size)
        screen.pointer = { [unowned self] in
            shape = ["pointer": .pointingHand, "text": .iBeam, "crosshair": .crosshair, "grab": .openHand, "grabbing": .closedHand,
                     "not-allowed": .operationNotAllowed, "ew-resize": .resizeLeftRight, "ns-resize": .resizeUpDown][$0] ?? .arrow
            window?.invalidateCursorRects(for: self)
        }
    }

    required init?(coder: NSCoder) { fatalError() }

    override var isOpaque: Bool { true }
    override var acceptsFirstResponder: Bool { true }

    // ---------------- size ----------------

    /// The size of the letters. 0 is the usual one.
    func setSize(_ wanted: CGFloat) {
        size = wanted == 0 ? 13 : min(max(wanted, 9), 28)
        UserDefaults.standard.set(Double(size), forKey: "size")
        let plain = NSFont.monospacedSystemFont(ofSize: size, weight: .regular), bold = NSFont.monospacedSystemFont(ofSize: size, weight: .bold)
        func slanted(_ font: NSFont) -> NSFont { NSFont(descriptor: font.fontDescriptor.withSymbolicTraits(.italic), size: size) ?? font }
        fonts = [plain, bold, slanted(plain), slanted(bold)].map { $0 as CTFont }
        let letter = ("0" as NSString).size(withAttributes: [.font: plain]).width
        base = ceil(CTFontGetDescent(fonts[0])) + 1
        cell = CGSize(width: (letter * 2).rounded() / 2, height: ceil(CTFontGetAscent(fonts[0])) + base)
        (glyphs, others) = ([:], [:])
        fit()
        needsDisplay = true
    }

    /// Points for a window that shows so many letters.
    func room(columns: Int, rows: Int) -> NSSize {
        NSSize(width: CGFloat(columns) * cell.width + 2 * edge, height: CGFloat(rows) * cell.height + 2 * edge)
    }

    override func setFrameSize(_ newSize: NSSize) {
        super.setFrameSize(newSize)
        fit()
        needsDisplay = true
    }

    override func viewDidChangeBackingProperties() {
        super.viewDidChangeBackingProperties()
        needsDisplay = true
    }

    private func fit() {
        guard bounds.width > 100, bounds.height > 50 else { return }
        let columns = max(20, Int((bounds.width - 2 * edge) / cell.width)), rows = max(5, Int((bounds.height - 2 * edge) / cell.height))
        if columns != screen.columns || rows != screen.rows {
            screen.resize(columns: columns, rows: rows)
            resized()
        }
    }

    private func place(_ column: Int, _ row: Int, _ width: Int = 1) -> CGRect {
        CGRect(x: edge + CGFloat(column) * cell.width, y: bounds.height - edge - CGFloat(row + 1) * cell.height,
               width: CGFloat(width) * cell.width, height: cell.height)
    }

    // ---------------- drawing ----------------

    /// The program printed something: draw the lines that changed, once it is done with all of them.
    func refresh() {
        if screen.holding {
            let since = heldSince ?? Date()
            heldSince = since
            if Date().timeIntervalSince(since) < 0.2 {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.21) { [weak self] in self?.refresh() }
                return
            }
        }
        heldSince = nil
        let corner = screen.full && !screen.cells.isEmpty ? paints(screen.cells[0].style).paper : Style.gray
        if corner != around { (around, needsDisplay) = (corner, true) }
        for row in 0..<screen.rows where screen.changed[row] {
            setNeedsDisplay(CGRect(x: 0, y: place(0, row).minY, width: bounds.width, height: cell.height))
            screen.changed[row] = false
        }
    }

    private func color(_ value: UInt32) -> CGColor {
        if let known = colors[value] { return known }
        if colors.count > 5000 { colors = [:] }
        let made = CGColor(srgbRed: CGFloat(value >> 16) / 255, green: CGFloat(value >> 8 & 255) / 255, blue: CGFloat(value & 255) / 255, alpha: 1)
        colors[value] = made
        return made
    }

    private func paints(_ style: Style) -> (ink: UInt32, paper: UInt32) {
        var (ink, paper) = style.looks & Style.reverse == 0 ? (style.ink, style.paper) : (style.paper, style.ink)
        if style.looks & Style.dim != 0 {
            func mix(_ shift: UInt32) -> UInt32 { ((((ink >> shift) & 255) * 6 + ((paper >> shift) & 255) * 4) / 10) << shift }
            ink = mix(16) | mix(8) | mix(0)
        }
        paper &= 0xFFFFFF
        return (ink, paper)
    }

    override func draw(_ dirty: NSRect) {
        guard let context = NSGraphicsContext.current?.cgContext else { return }
        context.setFillColor(color(around))
        context.fill(dirty)
        context.textMatrix = .identity
        for row in 0..<screen.rows where place(0, row).insetBy(dx: -edge, dy: 0).intersects(dirty) { draw(row, context) }

        if !marked.isEmpty {  // an accent or a character that is still being typed
            let text = NSAttributedString(string: marked, attributes: [.font: fonts[0] as NSFont, .foregroundColor: NSColor.white,
                                                                       .backgroundColor: NSColor(white: 0.3, alpha: 1), .underlineStyle: 1])
            text.draw(at: place(screen.x, screen.y).origin)
        } else if screen.showsCursor {
            context.setFillColor(color(0xD6A7B3))
            var spot = place(screen.x, screen.y)
            spot.size.width = 2
            context.fill(spot)
        }
    }

    private func draw(_ row: Int, _ context: CGContext) {
        let columns = screen.columns, start = row * columns, cells = screen.cells[start..<(start + columns)]

        var from = 0
        while from < columns {  // what is behind the letters
            let paper = paints(cells[start + from].style).paper
            var to = from + 1
            while to < columns, paints(cells[start + to].style).paper == paper { to += 1 }
            if paper != around {
                context.setFillColor(color(paper))
                context.fill(place(from, row, to - from))
            }
            from = to
        }

        from = 0
        while from < columns {  // letters that look the same are drawn together
            let style = cells[start + from].style, ink = paints(style).ink
            var to = from, letters: [CGGlyph] = [], spots: [CGPoint] = []
            let font = Int(style.looks & Style.bold) | (style.looks & Style.italic != 0 ? 2 : 0)
            context.setFillColor(color(ink))
            context.setStrokeColor(color(ink))
            while to < columns, cells[start + to].style == style {
                let this = cells[start + to], spot = place(to, row, max(1, Int(this.width)))
                to += 1
                if this.text == " " || this.text.isEmpty { continue }
                let value = this.text.unicodeScalars.first?.value ?? 0
                if 0x2500...0x259F ~= value, shape(value, spot, context) { continue }
                if Picture.first...Picture.last ~= value {
                    guard let (picture, part) = screen.picture(value) else { continue }
                    let first = to - 1
                    while to < columns, (part + to - first) % picture.columns != 0, cells[start + to].style == style,
                          cells[start + to].text.unicodeScalars.first?.value == value + UInt32(to - first) { to += 1 }
                    draw(picture, part, place(first, row, to - first), ink, context)
                    continue
                }
                let glyph = glyph(this.text, font)
                if glyph != 0 {
                    letters.append(glyph)
                    spots.append(CGPoint(x: spot.minX, y: spot.minY + base))
                } else {
                    let free = to < columns && cells[start + to].text == " "
                    other(this.text, font, ink, spot, free ? cell.width : 0, context)
                }
            }
            if !letters.isEmpty { CTFontDrawGlyphs(fonts[font], letters, spots, letters.count, context) }
            let run = place(from, row, to - from)
            if style.looks & Style.underline != 0 { context.fill(CGRect(x: run.minX, y: run.minY + base - 2.5, width: run.width, height: 1)) }
            if style.looks & Style.strike != 0 { context.fill(CGRect(x: run.minX, y: run.minY + base + 4, width: run.width, height: 1)) }
            from = to
        }
    }

    /// Some places of a picture that are beside each other, starting with this part of it.
    private func draw(_ picture: Picture, _ part: Int, _ spot: CGRect, _ ink: UInt32, _ context: CGContext) {
        let scale = window?.backingScaleFactor ?? 2, size = CGSize(width: CGFloat(picture.columns) * cell.width, height: CGFloat(picture.rows) * cell.height)
        let box = CGRect(x: spot.minX - CGFloat(part % picture.columns) * cell.width,
                         y: spot.maxY + CGFloat(part / picture.columns) * cell.height - size.height, width: size.width, height: size.height)
        let side = min(size.width, size.height), place = picture.round ? box.insetBy(dx: (size.width - side) / 2, dy: (size.height - side) / 2) : box
        let pixels = CGSize(width: (place.width * scale).rounded(.down), height: (place.height * scale).rounded(.down))
        guard let image = picture.image(for: pixels, scale: scale, ready: { [weak self] in self?.needsDisplay = true }) else { return }

        // One pixel of the picture on one of the screen, if it has enough of them. Small ones may double.
        let wide = CGFloat(image.width), high = CGFloat(image.height), across = place.width / wide, down = place.height / high
        var zoom = picture.round ? max(across, down) : min(across, down, 1)
        if abs(zoom * scale - 1) < 0.03 { zoom = 1 / scale }
        func snap(_ number: CGFloat) -> CGFloat { (number * scale).rounded() / scale }
        let frame = CGRect(x: snap(place.midX - wide * zoom / 2), y: snap(place.midY - high * zoom / 2), width: wide * zoom, height: high * zoom)

        context.saveGState()
        context.clip(to: spot)
        let edge = picture.round ? CGPath(ellipseIn: place, transform: nil)
            : CGPath(roundedRect: frame, cornerWidth: min(4, frame.width / 2), cornerHeight: min(4, frame.height / 2), transform: nil)
        context.addPath(edge)
        context.clip()
        context.interpolationQuality = .high
        let light = max(ink >> 16 & 255, ink >> 8 & 255, ink & 255)
        if light == 255 {
            context.draw(image, in: frame)
        } else {  // something dark lies over it, such as the page behind a question. It doesn't darken what is see-through
            context.beginTransparencyLayer(auxiliaryInfo: nil)
            context.draw(image, in: frame)
            context.setBlendMode(.sourceAtop)
            context.setFillColor(CGColor(gray: 0, alpha: 1 - CGFloat(light) / 255))
            context.fill(frame)
            context.endTransparencyLayer()
        }
        context.restoreGState()
    }

    /// The font's own glyph, or 0 if another font has to help.
    private func glyph(_ text: String, _ font: Int) -> CGGlyph {
        let key = "\(font)\(text)"
        if let known = glyphs[key] { return known }
        var units = Array(text.utf16), found = [CGGlyph](repeating: 0, count: units.count)
        let whole = CTFontGetGlyphsForCharacters(fonts[font], &units, &found, units.count) && text.unicodeScalars.count == 1
        let glyph = whole ? found[0] : 0
        glyphs[key] = glyph
        return glyph
    }

    /// Emoji, Chinese and other characters the font doesn't have. They get smaller if they don't fit.
    private func other(_ text: String, _ font: Int, _ ink: UInt32, _ spot: CGRect, _ beside: CGFloat, _ context: CGContext) {
        let key = "\(font)\(text)"
        if others.count > 5000 { others = [:] }
        let line = others[key] ?? CTLineCreateWithAttributedString(NSAttributedString(string: text, attributes: [
            .font: fonts[font] as NSFont, NSAttributedString.Key(kCTForegroundColorFromContextAttributeName as String): true]))
        others[key] = line
        let width = CGFloat(CTLineGetTypographicBounds(line, nil, nil, nil)), scale = min(1, (spot.width + beside) / max(width, 1))
        context.saveGState()
        context.translateBy(x: spot.minX + max(0, (spot.width - width * scale) / 2), y: spot.minY + base + (1 - scale) * 3)
        context.scaleBy(x: scale, y: scale)
        context.textPosition = .zero
        CTLineDraw(line, context)
        context.restoreGState()
        context.textMatrix = .identity
    }

    /// Lines and blocks, drawn here so that they meet without gaps. Returns false for the few it doesn't know.
    private func shape(_ value: UInt32, _ spot: CGRect, _ context: CGContext) -> Bool {
        func part(_ left: CGFloat, _ low: CGFloat, _ right: CGFloat, _ high: CGFloat) {  // in eighths
            func snap(_ number: CGFloat) -> CGFloat { (number * 2).rounded() / 2 }
            let x = snap(spot.minX + spot.width * left / 8), y = snap(spot.minY + spot.height * low / 8)
            context.fill(CGRect(x: x, y: y, width: snap(spot.minX + spot.width * right / 8) - x, height: snap(spot.minY + spot.height * high / 8) - y))
        }
        switch value {
        case 0x2580: part(0, 4, 8, 8)
        case 0x2581...0x2588: part(0, 0, 8, CGFloat(value - 0x2580))
        case 0x2589...0x258F: part(0, 0, CGFloat(0x2590 - value), 8)
        case 0x2590: part(4, 0, 8, 8)
        case 0x2591...0x2593:
            context.saveGState()
            context.setAlpha(CGFloat(value - 0x2590) / 4)
            part(0, 0, 8, 8)
            context.restoreGState()
        case 0x2594: part(0, 7, 8, 8)
        case 0x2595: part(7, 0, 8, 8)
        case 0x2596...0x259F:  // quarters: 1 upper left, 2 upper right, 4 lower left, 8 lower right
            let quarters = [4, 8, 1, 13, 9, 7, 11, 2, 6, 14][Int(value - 0x2596)]
            if quarters & 1 != 0 { part(0, 4, 4, 8) }
            if quarters & 2 != 0 { part(4, 4, 8, 8) }
            if quarters & 4 != 0 { part(0, 0, 4, 4) }
            if quarters & 8 != 0 { part(4, 0, 8, 4) }
        default:
            // Lines from the middle: 1 up, 2 right, 4 down, 8 left. Heavy ones are the same but thicker.
            let light: [UInt32: Int] = [0x2500: 10, 0x2502: 5, 0x250C: 6, 0x2510: 12, 0x2514: 3, 0x2518: 9, 0x251C: 7, 0x2524: 13, 0x252C: 14,
                                        0x2534: 11, 0x253C: 15, 0x256D: 6, 0x256E: 12, 0x256F: 9, 0x2570: 3, 0x2574: 8, 0x2575: 1, 0x2576: 2, 0x2577: 4]
            let heavy: [UInt32: Int] = [0x2501: 10, 0x2503: 5, 0x250F: 6, 0x2513: 12, 0x2517: 3, 0x251B: 9, 0x2523: 7, 0x252B: 13, 0x2533: 14,
                                        0x253B: 11, 0x254B: 15, 0x2578: 8, 0x2579: 1, 0x257A: 2, 0x257B: 4]
            guard let arms = light[value] ?? heavy[value] else { return false }
            let middle = CGPoint(x: spot.midX, y: spot.midY)
            let ends = [(1, CGPoint(x: middle.x, y: spot.maxY)), (2, CGPoint(x: spot.maxX, y: middle.y)), (4, CGPoint(x: middle.x, y: spot.minY)),
                        (8, CGPoint(x: spot.minX, y: middle.y))].filter { arms & $0.0 != 0 }.map(\.1)
            context.setLineWidth(heavy[value] == nil ? 1 : 2)
            context.setLineCap(.butt)
            context.beginPath()
            if 0x256D...0x2570 ~= value {
                context.move(to: ends[0])
                context.addArc(tangent1End: middle, tangent2End: ends[1], radius: min(spot.width, spot.height) / 2)
                context.addLine(to: ends[1])
            } else {
                for end in ends {
                    context.move(to: middle)
                    context.addLine(to: end)
                }
                if ends.count > 1 { context.setLineCap(.square) }
            }
            context.strokePath()
        }
        return true
    }

    // ---------------- keys ----------------

    private func say(_ text: String) { send(Array(text.utf8)) }

    /// Moving and deleting as everywhere on a Mac, in the words terminals have for it.
    private func special(_ event: NSEvent) -> String? {
        let held = event.modifierFlags, shift = held.contains(.shift), option = held.contains(.option), command = held.contains(.command)
        let control = held.contains(.control)
        func key(_ letter: String, _ more: Int = 0) -> String {
            let sum = 1 + (shift ? 1 : 0) + more
            if let number = Int(letter) { return sum == 1 ? "\u{1B}[\(number)~" : "\u{1B}[\(number);\(sum)~" }
            return sum == 1 ? "\u{1B}[\(letter)" : "\u{1B}[1;\(sum)\(letter)"
        }
        let word = option || control ? 4 : 0  // Ctrl, for whole words
        switch event.specialKey {
        case .leftArrow?: return command ? key("H") : key("D", word)
        case .rightArrow?: return command ? key("F") : key("C", word)
        case .upArrow?: return command ? key("H", 4) : key("A", word)
        case .downArrow?: return command ? key("F", 4) : key("B", word)
        case .home?: return key("H", word)
        case .end?: return key("F", word)
        case .pageUp?: return key("5")
        case .pageDown?: return key("6")
        case .deleteForward?: return key("3", word)
        case .delete?, .backspace?: return command ? "\u{15}" : option || control ? "\u{17}" : "\u{7F}"
        case .carriageReturn?, .enter?, .newline?: return screen.moreKeys && (shift || option || control) ? "\u{1B}[13;2u" : "\r"
        case .backTab?: return "\u{1B}[Z"
        case .tab?: return shift ? "\u{1B}[Z" : "\t"
        default: return event.keyCode == 53 ? (screen.moreKeys ? "\u{1B}[27u" : "\u{1B}") : nil
        }
    }

    override func keyDown(with event: NSEvent) {
        NSCursor.setHiddenUntilMouseMoves(true)
        if marked.isEmpty {
            if let text = special(event) { return say(text) }
            let held = event.modifierFlags.intersection([.control, .command, .option])
            if held == .control {
                // Ctrl works like Cmd for the usual shortcuts.
                let does = ["c": #selector(copy(_:)), "x": #selector(cut(_:)), "v": #selector(paste(_:)), "a": #selector(selectAll(_:)), "z": #selector(undo(_:)), "y": #selector(redo(_:))]
                let key = event.charactersIgnoringModifiers?.lowercased() ?? ""
                if screen.full || key == "v" && screen.pastes, let action = does[key] {
                    tryToPerform(action, with: nil)
                } else if let text = event.characters, let first = text.unicodeScalars.first, first.value < 32 {
                    say(text)
                }
                return
            }
            if held.contains(.command) { return }
        }
        interpretKeyEvents([event])
    }

    private func command(_ keys: String) { if screen.full { say(keys) } }
    @objc func copy(_ sender: Any?) { command("\u{1B}[99;9u") }
    @objc func cut(_ sender: Any?) { command("\u{1B}[120;9u") }
    @objc func undo(_ sender: Any?) { command("\u{1B}[122;9u") }
    @objc func redo(_ sender: Any?) { command("\u{1B}[121;9u") }
    override func selectAll(_ sender: Any?) { command("\u{1B}[18~") }  // F7

    @objc func paste(_ sender: Any?) {
        let board = NSPasteboard.general
        if !board.canReadObject(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]), let text = board.string(forType: .string) {
            insert(text)
        } else {
            command("\u{16}")  // Lucy gets files and pictures from the clipboard herself
        }
    }

    /// Text that isn't typed letter by letter.
    private func insert(_ text: String) {
        let clean = text.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n")
            .unicodeScalars.filter { $0.value >= 32 && !(0x7F..<0xA0 ~= $0.value) || $0 == "\n" || $0 == "\t" }
        let safe = String(String.UnicodeScalarView(clean))
        if !safe.isEmpty { say(screen.pastes ? "\u{1B}[200~\(safe)\u{1B}[201~" : safe.replacingOccurrences(of: "\n", with: " ")) }
    }

    func insertText(_ string: Any, replacementRange: NSRange) {
        let text = (string as? NSAttributedString)?.string ?? string as? String ?? ""
        setMarked("")
        if text.unicodeScalars.count > 1 { insert(text) } else if !text.isEmpty { say(text) }
    }

    func setMarkedText(_ string: Any, selectedRange: NSRange, replacementRange: NSRange) {
        setMarked((string as? NSAttributedString)?.string ?? string as? String ?? "")
    }

    private func setMarked(_ text: String) {
        if text != marked { needsDisplay = true }
        marked = text
    }

    func unmarkText() { setMarked("") }
    func hasMarkedText() -> Bool { !marked.isEmpty }
    func markedRange() -> NSRange { marked.isEmpty ? NSRange(location: NSNotFound, length: 0) : NSRange(location: 0, length: marked.utf16.count) }
    func selectedRange() -> NSRange { NSRange(location: 0, length: 0) }
    func validAttributesForMarkedText() -> [NSAttributedString.Key] { [] }
    func attributedSubstring(forProposedRange range: NSRange, actualRange: NSRangePointer?) -> NSAttributedString? { nil }
    func characterIndex(for point: NSPoint) -> Int { 0 }
    func firstRect(forCharacterRange range: NSRange, actualRange: NSRangePointer?) -> NSRect {
        window?.convertToScreen(convert(place(screen.x, screen.y), to: nil)) ?? .zero
    }
    override func doCommand(by selector: Selector) {}

    // ---------------- mouse ----------------

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: .zero, options: [.mouseMoved, .activeInKeyWindow, .inVisibleRect], owner: self))
    }

    override func resetCursorRects() { addCursorRect(bounds, cursor: shape) }

    private func tell(_ button: Int, _ event: NSEvent, _ end: String = "M") {
        guard screen.mouse else { return }
        let point = convert(event.locationInWindow, from: nil), held = event.modifierFlags
        let column = min(max(Int(floor((point.x - edge) / cell.width)), 0), screen.columns - 1)
        let row = min(max(Int(floor((bounds.height - edge - point.y) / cell.height)), 0), screen.rows - 1)
        if button & 32 != 0, over == (column, row) { return }
        over = (column, row)
        let code = button + (held.contains(.shift) ? 4 : 0) + (held.contains(.option) ? 8 : 0) + (held.contains(.control) ? 16 : 0)
        say("\u{1B}[<\(code);\(column + 1);\(row + 1)\(end)")
    }

    override func mouseMoved(with event: NSEvent) { tell(35, event) }
    override func mouseDown(with event: NSEvent) {
        window?.makeFirstResponder(self)
        tell(0, event)
    }
    override func mouseDragged(with event: NSEvent) { tell(32, event) }
    override func mouseUp(with event: NSEvent) { tell(0, event, "m") }
    override func rightMouseDown(with event: NSEvent) { tell(2, event) }
    override func rightMouseDragged(with event: NSEvent) { tell(34, event) }
    override func rightMouseUp(with event: NSEvent) { tell(2, event, "m") }

    override func scrollWheel(with event: NSEvent) {
        if event.phase == .began { scrolled = .zero }
        let exact = event.hasPreciseScrollingDeltas
        scrolled.x += event.scrollingDeltaX * (exact ? 1 : 2 * cell.height)
        scrolled.y += event.scrollingDeltaY * (exact ? 1 : 2 * cell.height)
        let step = 2 * cell.height  // Textual moves two lines at a time
        for _ in 0..<20 where abs(scrolled.y) >= step {
            tell(scrolled.y > 0 ? 64 : 65, event)
            scrolled.y -= scrolled.y > 0 ? step : -step
        }
        for _ in 0..<20 where abs(scrolled.x) >= step {
            tell(scrolled.x > 0 ? 66 : 67, event)
            scrolled.x -= scrolled.x > 0 ? step : -step
        }
    }

    // ---------------- dropped files ----------------

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation { screen.pastes ? .copy : [] }
    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool { drop(sender.draggingPasteboard) }

    /// They arrive as their paths, as in other terminals.
    func drop(_ board: NSPasteboard) -> Bool {
        let files = board.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL] ?? []
        insert(files.map { "'" + $0.path.replacingOccurrences(of: "'", with: "'\\''") + "'" }.joined(separator: " "))
        return !files.isEmpty
    }

    // ---------------- the window ----------------

    func focus(_ on: Bool) { if screen.focus { say(on ? "\u{1B}[I" : "\u{1B}[O") } }

    override func isAccessibilityElement() -> Bool { true }
    override func accessibilityRole() -> NSAccessibility.Role? { .textArea }
    override func accessibilityLabel() -> String? { "Lucy" }
    override func accessibilityValue() -> Any? { (0..<screen.rows).map(screen.line).joined(separator: "\n") }
}
