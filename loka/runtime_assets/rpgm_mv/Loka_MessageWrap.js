/*:
 * @plugindesc Generic escape-aware word-wrap for Window_Message and optional Window_Help auto-fit.
 * @author loka-tl
 *
 * @param LeftMarginNoFace
 * @text Left Margin (No Face)
 * @type number
 * @min 0
 * @default 24
 *
 * @param RightMargin
 * @text Right Margin
 * @type number
 * @min 0
 * @default 24
 *
 * @param EnableHelpAutoFit
 * @text Enable Window_Help Auto-Fit
 * @type boolean
 * @default true
 */
(function() {
    'use strict';

    var params = (typeof PluginManager !== 'undefined' && PluginManager.parameters)
        ? PluginManager.parameters('Loka_MessageWrap')
        : {};
    var LEFT_MARGIN_NO_FACE = Number(params['LeftMarginNoFace'] || 24);
    var RIGHT_MARGIN = Number(params['RightMargin'] || 24);
    var ENABLE_HELP_AUTO_FIT = String(params['EnableHelpAutoFit'] || 'true') !== 'false';

    var ESCAPE_RE = /^\x1b(?:[A-Za-z_]+(?:\[[^\]]*\])?|[\$\.\|\^!><\{\}\\])/;
    var COLOR_RE = /\x1bC\[(\d+)\]/gi;
    var LEADING_COLOR_RE = /^\x1bC\[\d+\]/i;
    var ICON_RE = /^\x1bI\[\d+\]$/i;
    var WS_CHAR_RE = /^[ \t\u3000]$/;

    function splitUnits(str) {
        var units = [];
        var i = 0;
        while (i < str.length) {
            if (str.charAt(i) === '\x1b') {
                var m = ESCAPE_RE.exec(str.slice(i));
                if (m) {
                    units.push(m[0]);
                    i += m[0].length;
                    continue;
                }
            }
            units.push(str.charAt(i));
            i += 1;
        }
        return units;
    }

    function updateActiveColor(str, activeColor) {
        COLOR_RE.lastIndex = 0;
        var m;
        while ((m = COLOR_RE.exec(str)) !== null) {
            activeColor = parseInt(m[1], 10) === 0 ? '' : ('\x1bC[' + m[1] + ']');
        }
        return activeColor;
    }

    function measureUnit(win, unit) {
        if (unit.charAt(0) === '\x1b') {
            if (ICON_RE.test(unit)) {
                return Window_Base._iconWidth + 4;
            }
            if (unit === '\x1b{') {
                win.makeFontBigger();
                return 0;
            }
            if (unit === '\x1b}') {
                win.makeFontSmaller();
                return 0;
            }
            return 0;
        }
        return win.textWidth(unit);
    }

    function measureStr(win, str, applyFontChange) {
        var savedSize = win.contents.fontSize;
        var width = 0;
        var plain = '';
        var units = splitUnits(str);
        for (var i = 0; i < units.length; i++) {
            var u = units[i];
            if (u.charAt(0) === '\x1b') {
                if (plain) {
                    width += win.textWidth(plain);
                    plain = '';
                }
                width += measureUnit(win, u);
            } else {
                plain += u;
            }
        }
        if (plain) {
            width += win.textWidth(plain);
        }
        if (!applyFontChange) {
            win.contents.fontSize = savedSize;
        }
        return width;
    }

    function hasVisibleUnit(str) {
        var units = splitUnits(str);
        for (var i = 0; i < units.length; i++) {
            if (units[i].charAt(0) !== '\x1b' || ICON_RE.test(units[i])) {
                return true;
            }
        }
        return false;
    }

    function tokenizeLine(line) {
        var tokens = [];
        var i = 0;
        var buf = '';
        var bufType = null;

        function flushBuf() {
            if (buf) {
                tokens.push({ type: bufType, text: buf });
                buf = '';
                bufType = null;
            }
        }

        while (i < line.length) {
            var ch = line.charAt(i);
            if (ch === '\x1b') {
                var m = ESCAPE_RE.exec(line.slice(i));
                if (m) {
                    if (bufType === 'ws') {
                        flushBuf();
                    }
                    bufType = 'word';
                    buf += m[0];
                    i += m[0].length;
                    continue;
                }
            }
            if (WS_CHAR_RE.test(ch)) {
                if (bufType !== 'ws') {
                    flushBuf();
                    bufType = 'ws';
                }
                buf += ch;
            } else {
                if (bufType !== 'word') {
                    flushBuf();
                    bufType = 'word';
                }
                buf += ch;
            }
            i += 1;
        }
        flushBuf();
        return tokens;
    }

    function formatVisualLine(lineStr, lineStartColor) {
        if (lineStartColor && lineStr && !LEADING_COLOR_RE.test(lineStr)) {
            return lineStartColor + lineStr;
        }
        return lineStr;
    }

    function wrapConvertedText(win, text, maxWidth) {
        if (!text) {
            return text;
        }
        var savedFontSize = win.contents.fontSize;
        var outLines = [];
        var activeColor = '';
        try {
            var paragraphs = text.split('\n');
            for (var p = 0; p < paragraphs.length; p++) {
                var para = paragraphs[p];
                if (!para) {
                    outLines.push('');
                    continue;
                }
                var tokens = tokenizeLine(para);
                var lineStr = '';
                var lineStartColor = activeColor;
                var lineWidth = 0;
                var hasVisible = false;
                var pendingWs = '';
                var emittedCount = 0;

                for (var t = 0; t < tokens.length; t++) {
                    var tok = tokens[t];
                    if (tok.type === 'ws') {
                        if (!hasVisible && emittedCount === 0) {
                            lineStr += tok.text;
                            lineWidth += measureStr(win, tok.text, true);
                        } else {
                            pendingWs += tok.text;
                        }
                        continue;
                    }

                    var addStr = (hasVisible ? pendingWs : '') + tok.text;
                    var addWidth = measureStr(win, addStr, false);
                    if (lineWidth + addWidth <= maxWidth) {
                        lineStr += addStr;
                        lineWidth += measureStr(win, addStr, true);
                        activeColor = updateActiveColor(addStr, activeColor);
                        if (hasVisibleUnit(tok.text)) {
                            hasVisible = true;
                        }
                        pendingWs = '';
                        continue;
                    }

                    if (hasVisible) {
                        outLines.push(formatVisualLine(lineStr, lineStartColor));
                        emittedCount += 1;
                        lineStr = '';
                        lineStartColor = activeColor;
                        lineWidth = 0;
                        hasVisible = false;
                        pendingWs = '';
                    }

                    var wordWidth = measureStr(win, tok.text, false);
                    if (lineWidth + wordWidth <= maxWidth) {
                        lineStr += tok.text;
                        lineWidth += measureStr(win, tok.text, true);
                        activeColor = updateActiveColor(tok.text, activeColor);
                        if (hasVisibleUnit(tok.text)) {
                            hasVisible = true;
                        }
                    } else {
                        var units = splitUnits(tok.text);
                        for (var u = 0; u < units.length; u++) {
                            var unit = units[u];
                            var unitWidth = measureStr(win, unit, false);
                            if (hasVisible && lineWidth + unitWidth > maxWidth) {
                                outLines.push(formatVisualLine(lineStr, lineStartColor));
                                emittedCount += 1;
                                lineStr = '';
                                lineStartColor = activeColor;
                                lineWidth = 0;
                                hasVisible = false;
                            }
                            lineStr += unit;
                            lineWidth += measureStr(win, unit, true);
                            activeColor = updateActiveColor(unit, activeColor);
                            if (unit.charAt(0) !== '\x1b' || ICON_RE.test(unit)) {
                                hasVisible = true;
                            }
                        }
                    }
                }

                if (lineStr || emittedCount === 0) {
                    outLines.push(formatVisualLine(lineStr, lineStartColor));
                }
            }
        } finally {
            win.contents.fontSize = savedFontSize;
        }
        return outLines.join('\n');
    }

    var _Window_Message_startMessage = Window_Message.prototype.startMessage;
    Window_Message.prototype.startMessage = function() {
        _Window_Message_startMessage.call(this);
        if (this._textState && this._textState.text) {
            var hasFace = typeof $gameMessage !== 'undefined' && $gameMessage && $gameMessage.faceName() !== '';
            var leftPad = hasFace ? 168 : LEFT_MARGIN_NO_FACE;
            var maxWidth = Math.max(200, this.contentsWidth() - leftPad - RIGHT_MARGIN);
            this._textState.text = wrapConvertedText(this, this._textState.text, maxWidth);
            this._textState.height = this.calcTextHeight(this._textState, false);
        }
    };

    if (ENABLE_HELP_AUTO_FIT) {
        var _Window_Help_standardFontSize = Window_Help.prototype.standardFontSize;
        Window_Help.prototype.standardFontSize = function() {
            if (this._lokaWrapFontSize) {
                return this._lokaWrapFontSize;
            }
            return _Window_Help_standardFontSize.call(this);
        };

        Window_Help.prototype.refresh = function() {
            this.contents.clear();
            if (!this._text) {
                return;
            }
            var pad = typeof this.textPadding === 'function' ? this.textPadding() : this.itemPadding();
            var baseSize = _Window_Help_standardFontSize.call(this);
            var maxWidth = Math.max(100, this.contentsWidth() - pad * 2);
            var availHeight = this.contentsHeight();
            var converted = this.convertEscapeCharacters(this._text);
            var candidates = [baseSize, 22, 20, 18, 16, 14];
            var savedFontSize = this.contents.fontSize;
            var chosenSize = 14;
            var chosenText = converted;
            try {
                for (var i = 0; i < candidates.length; i++) {
                    var sz = candidates[i];
                    if (sz > baseSize) {
                        continue;
                    }
                    this.contents.fontSize = sz;
                    var wrapped = wrapConvertedText(this, converted, maxWidth);
                    var totalHeight = this.calcTextHeight({ text: wrapped, index: 0 }, true);
                    chosenSize = sz;
                    chosenText = wrapped;
                    if (totalHeight <= availHeight) {
                        break;
                    }
                }
            } finally {
                this.contents.fontSize = savedFontSize;
            }
            this._lokaWrapFontSize = chosenSize;
            try {
                this.resetFontSettings();
                var textState = {
                    index: 0,
                    x: pad,
                    y: 0,
                    left: pad,
                    text: chosenText
                };
                textState.height = this.calcTextHeight(textState, false);
                while (textState.index < textState.text.length) {
                    this.processCharacter(textState);
                }
            } finally {
                this._lokaWrapFontSize = null;
                this.resetFontSettings();
            }
        };
    }
})();
