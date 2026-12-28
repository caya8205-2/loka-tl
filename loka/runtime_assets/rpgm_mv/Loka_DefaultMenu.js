/*:
 * @plugindesc Restore standard RPG Maker MV/MZ title and main menu text command windows.
 * @author loka-tl
 *
 * @param RestoreTitleMenu
 * @text Restore Title Menu
 * @type boolean
 * @default true
 *
 * @param RestoreInGameMenu
 * @text Restore In-Game Menu
 * @type boolean
 * @default true
 */
(function() {
    'use strict';

    var params = (typeof PluginManager !== 'undefined' && PluginManager.parameters)
        ? PluginManager.parameters('Loka_DefaultMenu')
        : {};
    var RESTORE_TITLE = String(params['RestoreTitleMenu'] || 'true') !== 'false';
    var RESTORE_MENU = String(params['RestoreInGameMenu'] || 'true') !== 'false';

    function boxWidth() {
        return (typeof Graphics !== 'undefined' && (Graphics.boxWidth || Graphics.width)) || 816;
    }

    function boxHeight() {
        return (typeof Graphics !== 'undefined' && (Graphics.boxHeight || Graphics.height)) || 624;
    }

    function isWindowOffScreen(win) {
        var bw = boxWidth();
        var bh = boxHeight();
        return (
            win.width <= 0 ||
            win.height <= 0 ||
            win.x < 0 ||
            win.y < 0 ||
            win.x + win.width > bw ||
            win.y + win.height > bh
        );
    }

    function ensureVisibleStyle(win) {
        win.visible = true;
        win.opacity = 255;
        win.contentsOpacity = 255;
        if (typeof win.setBackgroundType === 'function') {
            win.setBackgroundType(0);
        }
    }

    function ensureTitleWindowVisible(scene) {
        var win = scene._commandWindow;
        if (!win) {
            return;
        }
        if (!win.parent && typeof scene.addWindow === 'function') {
            scene.addWindow(win);
        }
        var bw = boxWidth();
        var bh = boxHeight();
        if (typeof scene.calcWindowHeight === 'function' && typeof scene.mainCommandWidth === 'function') {
            var count = typeof win.maxItems === 'function' ? win.maxItems() : 3;
            var rows = Math.max(3, Math.min(count || 3, 6));
            var targetW = Math.max(win.width || 0, scene.mainCommandWidth());
            var targetH = Math.min(scene.calcWindowHeight(rows, true), Math.max(64, bh - 32));
            if (isWindowOffScreen(win) || win.height < targetH || win.width < targetW) {
                var wx = Math.max(0, Math.floor((bw - targetW) / 2));
                var wy = Math.max(16, Math.min(bh - targetH - 16, Math.floor(bh - targetH - 96)));
                win.move(wx, wy, targetW, targetH);
                if (typeof win.createContents === 'function') {
                    win.createContents();
                }
                if (typeof win.refresh === 'function') {
                    win.refresh();
                }
                if (typeof win.selectLast === 'function') {
                    win.selectLast();
                }
            }
        } else if (isWindowOffScreen(win)) {
            if (typeof win.updatePlacement === 'function') {
                win.updatePlacement();
            }
            if (isWindowOffScreen(win)) {
                win.x = Math.max(0, Math.floor((bw - win.width) / 2));
                win.y = Math.max(16, Math.floor(bh - win.height - 96));
            }
        }
        ensureVisibleStyle(win);
    }

    function ensureMenuWindowVisible(scene) {
        var win = scene._commandWindow;
        if (!win) {
            return;
        }
        if (!win.parent && typeof scene.addWindow === 'function') {
            scene.addWindow(win);
        }
        if (isWindowOffScreen(win) || !win.visible || win.opacity === 0 || win.contentsOpacity === 0) {
            if (typeof scene.commandWindowRect === 'function' && typeof win.move === 'function') {
                var rect = scene.commandWindowRect();
                win.move(rect.x, rect.y, rect.width, rect.height);
                if (typeof win.createContents === 'function') {
                    win.createContents();
                }
                if (typeof win.refresh === 'function') {
                    win.refresh();
                }
            } else {
                win.x = 0;
                win.y = 0;
            }
            ensureVisibleStyle(win);
        }
    }

    if (RESTORE_TITLE && typeof Scene_Title !== 'undefined' && typeof Window_TitleCommand !== 'undefined') {
        var _Window_TitleCommand_makeCommandList = Window_TitleCommand.prototype.makeCommandList;
        Window_TitleCommand.prototype.makeCommandList = function() {
            if (typeof _Window_TitleCommand_makeCommandList === 'function') {
                _Window_TitleCommand_makeCommandList.call(this);
            }
            if (!this._list || this._list.length === 0) {
                var continueEnabled = this.isContinueEnabled();
                this.addCommand(TextManager.newGame, 'newGame');
                this.addCommand(TextManager.continue_, 'continue', continueEnabled);
                this.addCommand(TextManager.options, 'options');
            }
        };

        var _Scene_Title_createCommandWindow = Scene_Title.prototype.createCommandWindow;
        Scene_Title.prototype.createCommandWindow = function() {
            if (typeof _Scene_Title_createCommandWindow === 'function') {
                _Scene_Title_createCommandWindow.call(this);
            }
            if (!this._commandWindow) {
                if (typeof this.commandWindowRect === 'function') {
                    this._commandWindow = new Window_TitleCommand(this.commandWindowRect());
                } else {
                    this._commandWindow = new Window_TitleCommand();
                }
                this._commandWindow.setHandler('newGame', this.commandNewGame.bind(this));
                this._commandWindow.setHandler('continue', this.commandContinue.bind(this));
                this._commandWindow.setHandler('options', this.commandOptions.bind(this));
                this.addWindow(this._commandWindow);
            }
            ensureTitleWindowVisible(this);
        };

        var _Scene_Title_start = Scene_Title.prototype.start;
        Scene_Title.prototype.start = function() {
            if (typeof _Scene_Title_start === 'function') {
                _Scene_Title_start.call(this);
            }
            if (this._commandWindow) {
                ensureTitleWindowVisible(this);
                this._commandWindow.open();
                this._commandWindow.activate();
            }
        };
    }

    if (RESTORE_MENU && typeof Scene_Menu !== 'undefined' && typeof Window_MenuCommand !== 'undefined') {
        var _Window_MenuCommand_makeCommandList = Window_MenuCommand.prototype.makeCommandList;
        Window_MenuCommand.prototype.makeCommandList = function() {
            if (typeof _Window_MenuCommand_makeCommandList === 'function') {
                _Window_MenuCommand_makeCommandList.call(this);
            }
            if (!this._list || this._list.length === 0) {
                this.addMainCommands();
                this.addFormationCommand();
                this.addOriginalCommands();
                this.addOptionsCommand();
                this.addSaveCommand();
                this.addGameEndCommand();
            }
        };

        var _Scene_Menu_createCommandWindow = Scene_Menu.prototype.createCommandWindow;
        Scene_Menu.prototype.createCommandWindow = function() {
            if (typeof _Scene_Menu_createCommandWindow === 'function') {
                _Scene_Menu_createCommandWindow.call(this);
            }
            if (!this._commandWindow) {
                if (typeof this.commandWindowRect === 'function') {
                    this._commandWindow = new Window_MenuCommand(this.commandWindowRect());
                } else {
                    this._commandWindow = new Window_MenuCommand(0, 0);
                }
                this._commandWindow.setHandler('item', this.commandItem.bind(this));
                this._commandWindow.setHandler('skill', this.commandPersonal.bind(this));
                this._commandWindow.setHandler('equip', this.commandPersonal.bind(this));
                this._commandWindow.setHandler('status', this.commandPersonal.bind(this));
                this._commandWindow.setHandler('formation', this.commandFormation.bind(this));
                this._commandWindow.setHandler('options', this.commandOptions.bind(this));
                this._commandWindow.setHandler('save', this.commandSave.bind(this));
                this._commandWindow.setHandler('gameEnd', this.commandGameEnd.bind(this));
                this._commandWindow.setHandler('cancel', this.popScene.bind(this));
                this.addWindow(this._commandWindow);
            }
            ensureMenuWindowVisible(this);
        };

        var _Scene_Menu_start = Scene_Menu.prototype.start;
        Scene_Menu.prototype.start = function() {
            if (typeof _Scene_Menu_start === 'function') {
                _Scene_Menu_start.call(this);
            }
            if (this._commandWindow) {
                ensureMenuWindowVisible(this);
                this._commandWindow.open();
                this._commandWindow.activate();
            }
        };
    }
})();
