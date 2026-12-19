import QtQuick
import QtQuick.Window
import QtQuick.Layouts
import QtQuick.Dialogs
import QtQuick.Controls as QQC
import QtCore
import App 1.0

Window {
    id: win
    width: 1040
    height: 720
    minimumWidth: 840
    minimumHeight: 620
    // started at login with --tray: stay in the tray until opened from it
    visible: !background.startHidden
    color: Theme.bg
    title: "Deadband"

    // Closing either hides to the tray (Settings → Startup) or quits; the app no
    // longer quits on its own when the last window closes.
    onClosing: function (close) {
        if (background.shouldHideOnClose()) {
            close.accepted = false
            win.hide()
            background.windowWasHidden()
        } else {
            Qt.quit()
        }
    }
    Connections {
        target: background
        function onShowRequested() {
            win.show(); win.raise(); win.requestActivate()
            background.windowShown()
        }
    }

    property int currentTab: 0
    property bool settingsOpen: false
    property int settingsTab: 0          // Settings sidebar: General / Look / Devices / Help
    property bool gamesOpen: false       // the Game profiles panel (top-bar gamepad button)
    readonly property bool hasGameProfiles: typeof gameProfiles !== "undefined" && gameProfiles.available
    // Which device the app drives: the controller shell or the G502 X mouse. The
    // device picker flips this, which swaps the nav tabs + content below.
    property string activeDevice: "controller"       // "controller" | "mouse"
    // Name of the mouse profile currently being edited — used by the reset
    // button's label, confirm prompt and tooltip so they always agree.
    readonly property string selectedProfileLabel: {
        for (var i = 0; i < mouse.profiles.length; i++)
            if (mouse.profiles[i].sector === mouse.selectedProfile)
                return mouse.profiles[i].label
        return qsTranslate("UI", "this profile")
    }
    // Tabs follow what the connected controller actually has, so a profile
    // without (say) mapped lighting or vibration motors doesn't get an empty page.
    readonly property var controllerTabs: bridge.remapOnly
        ? (bridge.seFullView ? ["Rebinds", "Sticks", "Triggers", "Vibration"] : ["Rebinds"])
        : bridge.isG7Pro
        ? ["Rebinds", "Sticks"].concat(bridge.hasMotion ? ["Motion"] : [])
          .concat(["Triggers", "Vibration", "Device"])
          // A controller with no editable profile banks (the Kaleid: lighting is
          // mapped, its profile banks are read-confirmed only) gets no profile
          // editor tabs, rather than pages that can read but never write.
        : (bridge.hasProfileEditor
             ? ["Rebinds", "Sticks"]
               .concat(bridge.hasMotion ? ["Motion"] : [])
               .concat(["Triggers"])
               .concat(bridge.hasVibration ? ["Vibration"] : [])
             : [])
          .concat(bridge.lightingStyle !== "none" ? ["Lights"] : [])
          .concat(bridge.hasMacros ? ["Macros"] : [])
    readonly property var mouseTabs: ["Buttons", "DPI", "Macros"]
    readonly property var tabs: activeDevice === "mouse" ? mouseTabs : controllerTabs
    readonly property var tabLabels: ({
        "Rebinds": qsTranslate("UI", "Rebinds"),
        "Sticks": qsTranslate("UI", "Sticks"),
        "Triggers": qsTranslate("UI", "Triggers"),
        "Vibration": qsTranslate("UI", "Vibration"),
        "Motion": qsTranslate("UI", "Motion"),
        "Device": qsTranslate("UI", "Device"),
        "Lights": qsTranslate("UI", "Lights"),
        "Macros": qsTranslate("UI", "Macros"),
        "Buttons": qsTranslate("UI", "Buttons"),
        "DPI": qsTranslate("UI", "DPI")
    })
    // Card vertical-compression is global (only one page shows at a time); reset it
    // to full on every tab switch so the newly-shown page's FitScroll re-fits from
    // scratch and a page never inherits another's compression.
    onCurrentTabChanged: Theme.vComp = 1
    onActiveDeviceChanged: { currentTab = 0; Theme.vComp = 1 }

    // Persisted appearance prefs, applied to the Theme singleton on load and
    // whenever the user changes them in Settings → Appearance. Theme colors are
    // stored as a JSON {token: "#rrggbb"} map so a partial theme only overrides
    // the tokens the user actually touched; the rest fall back to Theme's defaults.
    Settings {
        id: appearance
        category: "appearance"
        property string density: "comfortable"
        property string themeJson: "{}"     // {token: colorString} overrides
        property string bgImage: ""         // background image file url ("" = none)
        property real   bgDim: 0.55          // 0 = full image .. 1 = full theme bg
        property string bgFill: "crop"       // crop | fit | stretch | tile
        property string bgPattern: ""        // Patterns id; drawn instead of bgImage
        property string bgPatternJson: "{}"  // see Patterns.json
        property string ctrlPicJson: "{}"    // {controller model: picture file url}
    }

    // Friendly per-controller names ("Black", "White"), keyed by USB PORT.
    //
    // Port is the ONLY key available: identical models report the same PID, the same
    // bcdDevice, and a USB serial that is a firmware constant shared across models —
    // the genuinely unique id (an RF MAC) lives in dongle flash and is readable only
    // from the bootloader, i.e. never while the device is in use. So a name follows
    // the PORT, not the hardware: move a dongle to another socket and its name stays
    // behind. That's a real limitation, surfaced in the UI rather than hidden.
    Settings {
        id: ctrlNames
        category: "controllers"
        property string namesJson: "{}"     // {usb port id: friendly name}
    }
    // One-off notes the user has dismissed ("Got it"), so they don't nag.
    Settings {
        id: hints
        category: "hints"
        property bool protonPollRateSeen: false
    }
    Connections {
        target: Patterns
        function onCurrentChanged() { appearance.bgPattern = Patterns.current }
        function onJsonChanged() { appearance.bgPatternJson = Patterns.json }
    }
    Component.onCompleted: {
        Patterns.json = appearance.bgPatternJson
        Patterns.current = appearance.bgPattern
        Theme.density = appearance.density
        applyThemeJson()
        _loadPictures()
        _loadNames()
    }
    // If the mouse is unplugged while it's the active device, fall back to controller.
    Connections {
        target: mouse
        function onPresenceChanged() {
            if (!mouse.present && win.activeDevice === "mouse")
                win.activeDevice = "controller"
        }
    }
    Connections {
        target: bridge
        function onControllerChanged() { win.currentTab = 0; Theme.vComp = 1 }
    }
    function setDensity(d) { Theme.density = d; appearance.density = d }

    // --- controller naming (port-keyed; see the ctrlNames Settings note) ------
    property var controllerNames: ({})
    function _loadNames() {
        try { controllerNames = JSON.parse(ctrlNames.namesJson || "{}") }
        catch (e) { controllerNames = ({}) }
    }
    // friendly name for a port id, or "" when the user hasn't named it
    function nameFor(id) {
        var n = controllerNames[id]
        return (n && n.length) ? n : ""
    }
    function setControllerName(id, name) {
        var o = {}
        for (var k in controllerNames) o[k] = controllerNames[k]
        name = (name || "").trim()
        if (name.length) o[id] = name; else delete o[id]     // blank clears it
        controllerNames = o                                  // reassign: notifies bindings
        ctrlNames.namesJson = JSON.stringify(o)
    }

    // --- custom controller pictures (per model; see ControllerView) ----------
    function _loadPictures() {
        try { Theme.ctrlPictures = JSON.parse(appearance.ctrlPicJson || "{}") }
        catch (e) { Theme.ctrlPictures = ({}) }
    }
    function setControllerPicture(model, url) {
        if (!model) return
        var o = {}
        for (var k in Theme.ctrlPictures) o[k] = Theme.ctrlPictures[k]
        if (url) o[model] = url; else delete o[model]
        Theme.ctrlPictures = o                               // reassign: notifies bindings
        appearance.ctrlPicJson = JSON.stringify(o)
    }
    property string pictureStatus: ""

    // --- theme helpers (apply live + persist) --------------------------------
    function _parseTheme() {
        try { return JSON.parse(appearance.themeJson || "{}") } catch (e) { return {} }
    }
    function _currentThemeMap() {
        var colors = {}
        for (var i = 0; i < Theme.themeKeys.length; i++) {
            var key = Theme.themeKeys[i].key
            colors[key] = Theme[key].toString()
        }
        return colors
    }
    function applyThemeJson() { Theme.applyColors(_parseTheme()) }
    function setThemeColor(key, c) {
        Theme[key] = c
        var o = _parseTheme(); o[key] = c.toString(); appearance.themeJson = JSON.stringify(o)
    }
    function applyPreset(colors) {
        Theme.resetColors(); Theme.applyColors(colors)
        var o = {}
        for (var i = 0; i < Theme.themeKeys.length; i++) {
            var k = Theme.themeKeys[i].key; o[k] = Theme[k].toString()
        }
        appearance.themeJson = JSON.stringify(o)
    }
    function resetTheme() { Theme.resetColors(); appearance.themeJson = "{}" }
    function applyImportedTheme(themeJson) {
        try {
            var imported = JSON.parse(themeJson), colors = imported.colors
            Theme.resetColors(); Theme.applyColors(colors)
            var normalized = {}
            for (var i = 0; i < Theme.themeKeys.length; i++) {
                var key = Theme.themeKeys[i].key
                if (colors[key] !== undefined) normalized[key] = colors[key]
            }
            appearance.themeJson = JSON.stringify(normalized)
            if (imported.pattern) Patterns.apply(imported.pattern)
            themeFileStatus = qsTranslate("UI", "Theme imported")
            themeFileError = false
        } catch (e) {
            themeFileStatus = qsTranslate("UI", "Could not import theme: ") + e
            themeFileError = true
        }
    }
    property string themeFileStatus: ""
    property bool themeFileError: false

    // Is the chosen background a video (played by MediaPlayer) vs a still/gif
    // image (AnimatedImage)? Drives which background layer is active.
    readonly property bool bgShowsImage: appearance.bgImage !== "" && !Patterns.active
    readonly property bool bgIsVideo: bgShowsImage && /\.(webm|mp4|mkv|mov|m4v)$/i.test("" + appearance.bgImage)

    // File picker for the background (png / jpeg / gif image, or webm / mp4 video).
    FileDialog {
        id: bgDialog
        title: qsTranslate("UI", "Choose a background image or video")
        nameFilters: [qsTranslate("UI", "Images & video (*.png *.jpg *.jpeg *.gif *.webm *.mp4 *.mkv *.mov *.m4v)"),
                      qsTranslate("UI", "Images (*.png *.jpg *.jpeg *.gif)"),
                      qsTranslate("UI", "Video (*.webm *.mp4 *.mkv *.mov *.m4v)"),
                      qsTranslate("UI", "All files (*)")]
        onAccepted: { appearance.bgImage = selectedFile.toString(); Patterns.current = "" }
    }
    FileDialog {
        id: ctrlPicDialog
        title: qsTranslate("UI", "Choose a picture for %1").arg(bridge.controllerName)
        nameFilters: [qsTranslate("UI", "Images (*.png *.jpg *.jpeg *.webp *.svg)"), qsTranslate("UI", "All files (*)")]
        onAccepted: win.setControllerPicture(bridge.controllerName, selectedFile.toString())
    }
    SaveDialog {
        id: ctrlTemplateDialog
        title: qsTranslate("UI", "Save the %1 template").arg(bridge.controllerName)
        nameFilters: [qsTranslate("UI", "PNG images (*.png)")]
        defaultSuffix: "png"
        currentFolder: StandardPaths.writableLocation(StandardPaths.PicturesLocation)
        onAccepted: {
            var target = selectedFile
            // the preview shows the plain outline for the one frame the grab
            // takes, rendered at 2000px wide whatever size it is on screen
            previewView.template = true
            previewView.grabToImage(function (result) {
                previewView.template = false
                win.pictureStatus = result.saveToFile(target)
                    ? qsTranslate("UI", "Template saved") : qsTranslate("UI", "Could not save the template there")
            }, Qt.size(2000, Math.round(2000 / previewView.aspect)))
        }
    }
    SaveDialog {
        id: exportThemeDialog
        title: qsTranslate("UI", "Export theme")
        nameFilters: [qsTranslate("UI", "JSON files (*.json)")]
        defaultSuffix: "json"
        currentFolder: StandardPaths.writableLocation(StandardPaths.DocumentsLocation)
        onAccepted: {
            var err = bridge.exportTheme(selectedFile, JSON.stringify(win._currentThemeMap()),
                                         JSON.stringify(Patterns.active))
            win.themeFileStatus = err ? qsTranslate("UI", "Could not export theme: ") + err : qsTranslate("UI", "Theme exported")
            win.themeFileError = !!err
        }
    }
    FileDialog {
        id: importThemeDialog
        fileMode: FileDialog.OpenFile
        title: qsTranslate("UI", "Import theme")
        nameFilters: [qsTranslate("UI", "JSON files (*.json)")]
        onAccepted: {
            var result = bridge.importTheme(selectedFile)
            if (result.indexOf("ERROR:") === 0) {
                win.themeFileStatus = qsTranslate("UI", "Could not import theme: ") + result.slice(6)
                win.themeFileError = true
            } else {
                win.applyImportedTheme(result)
            }
        }
    }

    // Base wash: a faint themed glow at the top (Theme.bgGlow) fading into the
    // background, like the first-party app. Bound to the theme tokens so it
    // recolors live when the user picks a new palette.
    Rectangle {
        anchors.fill: parent
        gradient: Gradient {
            orientation: Gradient.Vertical
            GradientStop { position: 0.0; color: Theme.bgGlow }
            GradientStop { position: 0.45; color: Theme.bg }
            GradientStop { position: 1.0; color: Theme.bg }
        }
    }

    // Optional user background. Two layers, one active at a time: AnimatedImage for
    // stills/gifs (png/jpeg/gif), a muted looping MediaPlayer→VideoOutput for video
    // (webm/mp4/…). Both sit above the base wash and below all content; a themed dim
    // overlay keeps cards/text readable over busy media (0 = full media, 1 = theme bg).
    AnimatedImage {
        id: bgImg
        anchors.fill: parent
        visible: source != "" && !win.bgIsVideo
        source: win.bgIsVideo || !win.bgShowsImage ? "" : appearance.bgImage
        fillMode: appearance.bgFill === "fit" ? Image.PreserveAspectFit
                : appearance.bgFill === "stretch" ? Image.Stretch
                : appearance.bgFill === "tile" ? Image.Tile
                : Image.PreserveAspectCrop
        asynchronous: true
        cache: false
        speed: 1.0
    }
    // Video layer, loaded LAZILY and only when a video is chosen — it lives in a
    // separate file that imports QtMultimedia, so a system WITHOUT the multimedia
    // backend still runs the app (and image backgrounds) fine; only video degrades.
    Loader {
        id: bgVideoLoader
        anchors.fill: parent
        active: win.bgIsVideo
        source: Qt.resolvedUrl("App/VideoBackground.qml")
        onLoaded: { item.src = appearance.bgImage; item.fillModeStr = appearance.bgFill }
        Connections {
            target: appearance
            function onBgImageChanged() { if (bgVideoLoader.item) bgVideoLoader.item.src = appearance.bgImage }
            function onBgFillChanged()  { if (bgVideoLoader.item) bgVideoLoader.item.fillModeStr = appearance.bgFill }
        }
    }
    PatternBackground { anchors.fill: parent; pattern: Patterns.active }
    Rectangle {
        anchors.fill: parent
        visible: win.bgShowsImage || Patterns.active !== null
        color: Theme.bg
        opacity: Patterns.active ? Patterns.active.dim : appearance.bgDim
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        // ---------------------------------------------------------- top bar
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 58
            color: Theme.navBar
            z: 100   // keep the mouse-mode help tooltip above the nav/content below
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 20
                anchors.rightMargin: win.hasGameProfiles ? 108 : 68   // reserve space for the pinned games + gear buttons (right)
                // NOTE: do NOT clip this row to stop overflow reaching the gear --
                // HelpIcon's bubble is a plain child drawn BELOW the 58px bar (not a
                // Popup), so clipping here cuts the mouse-mode tooltip in half. The
                // compact thresholds below are what keep the bar inside its bounds.
                spacing: win.width < 1000 ? 10 : 18

                // Logo — doubles as the DEMO indicator: in demo mode the tile shows
                // "!" (warn colour) and the wordmark reads "DEMO", so demo state is
                // obvious without a separate badge crowding the bar.
                RowLayout {
                    spacing: 8
                    // The app's gamepad mark on a THEMED tile. The launcher icon can't
                    // follow the theme (it's a static PNG the desktop renders), but this
                    // one can, so it's drawn as accent + a bare white glyph rather than
                    // the launcher art — which bakes in the default red and would clash
                    // once the user picks another palette. White on accent stays legible
                    // on every preset, since accent is always a saturated colour.
                    Rectangle {
                        Layout.preferredWidth: 26; Layout.preferredHeight: 26
                        radius: 6
                        color: bridge.demoMode ? Theme.warn : Theme.accent
                        Image {
                            visible: !bridge.demoMode
                            // Two pre-tinted glyphs rather than a runtime colour
                            // overlay: recolouring an Image needs QtQuick.Effects,
                            // and the app deliberately avoids optional QML modules
                            // that may not be installed (see VideoBackground).
                            source: assetsDir + (Theme.accentIsLight ? "glyph-pad-dark.png"
                                                                     : "glyph-pad.png")
                            anchors.centerIn: parent
                            width: 17; height: 17
                            fillMode: Image.PreserveAspectFit
                            smooth: true; mipmap: true
                        }
                        // Demo mode swaps the glyph for a "!" on the warn tile.
                        Text {
                            visible: bridge.demoMode
                            anchors.centerIn: parent
                            text: "!"; color: "white"
                            font.bold: true; font.pixelSize: 16
                        }
                    }
                    Text {
                        // "DEMO" is short so it always shows; the longer wordmark
                        // hides when the bar is tight (the tile still brands it).
                        visible: bridge.demoMode || win.width >= 940
                        text: bridge.demoMode ? "DEMO" : "DEADBAND"
                        color: bridge.demoMode ? Theme.warn : Theme.text
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontL
                        font.weight: Font.Bold
                        font.letterSpacing: 1
                    }
                }

                // names are port-keyed and live in Main's Settings, so pass the map
                // down — ControllerPicker is its own file and can't see `win`.
                ControllerPicker {
                    Layout.alignment: Qt.AlignVCenter
                    names: win.controllerNames
                    mousePresent: mouse.present
                    mouseActive: win.activeDevice === "mouse"
                    onPickController: function (id) {
                        bridge.selectController(id); win.activeDevice = "controller"
                    }
                    onPickMouse: win.activeDevice = "mouse"
                }

                // Expand only once the full-width bar actually fits. MEASURED: expanded
                // row implicitWidth peaks at ~1211 (cozy density, connected controller)
                // + 20 left margin + 68 gear reserve = 1299, so 1200 overflowed by ~99px
                // and the status text ran under the gear. 1320 leaves headroom for the
                // widest live content.
                // One page (the Super Nova) or none (the Kaleid): nothing to pick.
                ProfileBar { compact: win.width < 1320
                             visible: win.activeDevice === "controller" && bridge.profileCount > 1 }

                // The G7 Pro's config session toggle. It reports a STATE (while it's
                // claimed, games can't see the controller), so it carries a warn dot
                // rather than the accent fill: in that row, accent means "the profile
                // you're editing", and a filled button here read as a fifth profile.
                Rectangle {
                    visible: g7Session.visible
                    Layout.alignment: Qt.AlignVCenter
                    width: 1; height: 22; color: Theme.cardBorder
                }
                PillButton {
                    id: g7Session
                    visible: win.activeDevice === "controller" && bridge.hasConfigSession
                    Layout.alignment: Qt.AlignVCenter
                    label: bridge.configClaimed ? qsTranslate("UI", "Release to games") : qsTranslate("UI", "Configure controller")
                    statusDot: bridge.configClaimed ? Theme.warn : "transparent"
                    onClicked: bridge.setConfigClaimed(!bridge.configClaimed)
                }

                // The mouse's own onboard profiles (5 slots, named, stored on the
                // device). Picking one changes what the pages EDIT; making it the
                // running profile is a separate, explicit action.
                MouseProfileBar {
                    id: mouseProfiles
                    // Lower threshold than the controller's bar on purpose: five
                    // pills, and the NAMES are the reason to have them, so keep
                    // full labels down to widths where they still fit.
                    compact: win.width < 1150
                    Layout.alignment: Qt.AlignVCenter
                    visible: win.activeDevice === "mouse" && mouse.present
                             && mouse.profiles.length > 0
                }

                // Renames the selected profile in place. Making a profile active
                // is the double-click on its pill, so this is the button: renaming
                // is the rarer action and the one that needs an obvious affordance.
                PillButton {
                    id: renameBtn
                    Layout.alignment: Qt.AlignVCenter
                    visible: win.activeDevice === "mouse" && mouse.present
                             && mouse.selectedProfile > 0
                    enabled: !mouse.busy
                    label: win.width < 1450 ? "✎" : qsTranslate("UI", "✎ Rename")
                    onClicked: mouseProfiles.startRename()
                    HoverHandler { id: renameHover }
                    QQC.ToolTip {
                        parent: renameBtn
                        visible: renameHover.hovered
                        delay: 400
                        text: qsTranslate("UI", "Rename %1").arg(win.selectedProfileLabel) + ".\n" +
                              qsTranslate("UI", "Double-click a profile to switch the mouse to it.")
                    }
                }

                // Restore the selected profile from the mouse's OWN factory copy
                // in ROM — a real factory restore, not defaults invented by us.
                // Hidden on a device that exposes no out-of-box profile.
                ConfirmButton {
                    id: mouseResetBtn
                    Layout.alignment: Qt.AlignVCenter
                    visible: win.activeDevice === "mouse" && mouse.present
                             && mouse.resetSupported && mouse.selectedProfile > 0
                    enabled: !mouse.busy
                    label: win.width < 1450 ? "↺" : qsTranslate("UI", "↺ Reset profile")
                    confirmLabel: qsTranslate("UI", "Reset %1?").arg(win.selectedProfileLabel)
                    onConfirmed: mouse.resetProfile()
                    HoverHandler { id: mouseResetHover }
                    QQC.ToolTip {
                        parent: mouseResetBtn
                        visible: mouseResetHover.hovered
                        delay: 400
                        text: qsTranslate("UI", "Restores %1 to the mouse's\nfactory settings: buttons, G-Shift, DPI, rate and name.\nYour current settings are backed up first.").arg(win.selectedProfileLabel)
                    }
                }

                // Reset the ACTIVE profile to its factory defaults — lives beside
                // the profile pills since it acts on whichever profile is selected
                // (moved here from the Rebinds page). Hidden for controllers with
                // no reset path (G7/G7 Pro) or when no profile is selected.
                ConfirmButton {
                    id: resetBtn
                    Layout.alignment: Qt.AlignVCenter
                    visible: bridge.profile > 0 && bridge.profileResetSupported
                             && win.activeDevice === "controller"
                    label: win.width < 1320 ? "↺" : qsTranslate("UI", "↺ Reset profile")
                    confirmLabel: qsTranslate("UI", "Reset Profile %1?").arg(bridge.profile)
                    onConfirmed: bridge.resetProfileToDefault()
                    HoverHandler { id: resetHover }
                    QQC.ToolTip {
                        parent: resetBtn
                        visible: resetHover.hovered
                        delay: 400
                        text: qsTranslate("UI", "Resets only the current profile (P%1) to defaults.\nReset all %2 in Settings → Devices → Backup & Restore.").arg(bridge.profile).arg(bridge.profileCount)
                    }
                }

                Item { Layout.fillWidth: true }

                // Loads/unloads KDE's Game Controller (KWin) plugin so the
                // sticks drive the desktop cursor. Labelled by what it does, with
                // a help icon spelling out the plugin + on/off behaviour.
                Row {
                    visible: bridge.mouseModeAvailable && win.activeDevice === "controller"
                    Layout.alignment: Qt.AlignVCenter
                    spacing: 8
                    Text {
                        visible: win.width >= 1000   // hide label when narrow; help icon still explains
                        text: qsTranslate("UI", "Sticks → cursor"); color: Theme.textDim
                        font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                        anchors.verticalCenter: parent.verticalCenter
                    }
                    HelpIcon {
                        anchors.verticalCenter: parent.verticalCenter
                        text: qsTranslate("UI", "Toggles KDE's Game Controller (KWin) plugin.\n\nOn: the controller's sticks move your mouse pointer and the triggers click — handy from the couch.\n\nOff: the controller acts as a normal gamepad (games still read it directly).\n\nSame setting as System Settings → Game Controller; applied live and remembered.")
                    }
                    ToggleSwitch {
                        id: mmSwitch
                        anchors.verticalCenter: parent.verticalCenter
                        checked: bridge.mouseModeOn
                        onToggled: bridge.setMouseMode(mmSwitch.checked)
                    }
                }

                Rectangle {
                    visible: bridge.mouseModeAvailable && win.activeDevice === "controller"
                    Layout.alignment: Qt.AlignVCenter
                    width: 1; height: 24; color: Theme.cardBorder
                }

                StatusPill { compact: win.width < 1000; visible: win.activeDevice === "controller" }

                // Mouse status (when the G502 X is the active device): its OWN
                // battery / connection, read over HID++ — not the controller's.
                Row {
                    visible: win.activeDevice === "mouse"
                    Layout.alignment: Qt.AlignVCenter
                    spacing: 8
                    Rectangle {
                        anchors.verticalCenter: parent.verticalCenter
                        width: 8; height: 8; radius: 4
                        color: mouse.present ? Theme.ok : Theme.warn
                    }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: mouse.present ? qsTranslate("UI", "Connected") : qsTranslate("UI", "Not connected")
                        color: Theme.textDim
                        font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                    }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        visible: mouse.present && mouse.battery >= 0
                        text: mouse.battery + "%"
                        color: mouse.battery >= 0 && mouse.battery <= 15 ? Theme.warn : Theme.accent
                        font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                        font.weight: Font.DemiBold
                    }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        visible: mouse.present
                        text: mouse.wireless ? qsTranslate("UI", "Wireless") : qsTranslate("UI", "Wired")
                        color: Theme.textDim
                        font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                    }
                }
            }

            // Settings gear — pinned to the bar's right edge, OUTSIDE the RowLayout,
            // so a tight/overflowing bar can never push it off-screen (the StatusPill
            // to its left clips behind it instead). Declared after the RowLayout so
            // it draws on top; the RowLayout's rightMargin reserves its space.
            // Game profiles — pinned left of the gear, same treatment.
            Rectangle {
                objectName: "gamesButton"
                visible: win.hasGameProfiles
                anchors.right: gearBtn.left; anchors.rightMargin: 6
                anchors.verticalCenter: parent.verticalCenter
                width: 34; height: 34; radius: 8
                color: win.gamesOpen ? Theme.accent
                                     : (gamesHov.hovered ? Theme.cardHover : "transparent")
                Behavior on color { ColorAnimation { duration: 120 } }
                Image {
                    anchors.centerIn: parent
                    width: 22; height: 15; smooth: true; mipmap: true
                    fillMode: Image.PreserveAspectFit
                    // the glyph comes white and dark; pick whichever shows on this button
                    readonly property bool wantDark: win.gamesOpen ? Theme.accentIsLight
                                                                   : Theme._lum(Theme.text) < 0.5
                    source: assetsDir + (wantDark ? "glyph-pad-dark.png" : "glyph-pad.png")
                    opacity: win.gamesOpen ? 1 : (gamesHov.hovered ? 0.9 : 0.6)
                }
                HoverHandler { id: gamesHov }
                TapHandler { onTapped: { win.settingsOpen = false; win.gamesOpen = !win.gamesOpen } }
            }

            Rectangle {
                id: gearBtn
                anchors.right: parent.right; anchors.rightMargin: 20
                anchors.verticalCenter: parent.verticalCenter
                width: 34; height: 34; radius: 8
                color: win.settingsOpen ? Theme.accent
                                        : (gearHov.hovered ? Theme.cardHover : "transparent")
                Behavior on color { ColorAnimation { duration: 120 } }
                Text {
                    anchors.centerIn: parent; text: "⚙"; font.pixelSize: 18
                    color: win.settingsOpen ? "white" : Theme.textDim
                }
                HoverHandler { id: gearHov }
                TapHandler { onTapped: { win.gamesOpen = false; win.settingsOpen = !win.settingsOpen } }
            }
        }

        // ------------------------------------------------------------- nav
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: Math.max(52, navigation.implicitHeight + 16)
            color: Theme.bg
            Flow {
                id: navigation
                anchors.centerIn: parent
                width: parent.width - 24
                spacing: 6
                Repeater {
                    model: win.tabs
                    delegate: NavTab {
                        required property int index
                        required property string modelData
                        label: win.tabLabels[modelData]
                        active: win.currentTab === index
                        onClicked: win.currentTab = index
                    }
                }
                // Poll rate lives in the tab row rather than on a page: it's about
                // how often the controller reports EVERY input, so no single tab
                // owns it (it used to sit on Vibration, where nobody would look).
                // G7 SE applies it across all profiles; other models store it per
                // profile. It follows the profile bar and is staged like any other
                // edit -- the pending bar picks it up from whichever tab is open.
                Rectangle {
                    visible: pollDrop.visible
                    width: 1; height: 32; color: Theme.cardBorder
                }
                DropdownButton {
                    id: pollDrop
                    visible: win.activeDevice === "controller" && bridge.pollRates.length > 0
                    label: qsTranslate("UI", "Poll rate")
                    model: bridge.pollRates
                    enabled: bridge.pollRateEditable
                    opacity: enabled ? 1 : 0.45
                    placeholderText: bridge.pollRatePlaceholder
                    currentIndex: bridge.pollRateIndex
                    onActivated: (i) => bridge.setPoll(i)
                }
            }
            Rectangle { anchors.bottom: parent.bottom; width: parent.width
                        height: 1; color: Theme.cardBorder }
        }

        // ---------------------------------------------- G7 dongle without its pad
        // Some dongles stay on USB with their pad off (#56); saving would only
        // time out, so say what's going on. Apply is held by the bridge too.
        Rectangle {
            visible: win.activeDevice === "controller" && bridge.g7PadAbsent
            Layout.fillWidth: true
            Layout.leftMargin: 20; Layout.rightMargin: 20; Layout.topMargin: 10
            implicitHeight: padCol.implicitHeight + 20
            radius: Theme.radius
            color: Theme.card; border.color: Theme.warn; border.width: 1
            Column {
                id: padCol
                anchors.left: parent.left; anchors.right: parent.right
                anchors.top: parent.top; anchors.margins: 10
                anchors.leftMargin: 14; anchors.rightMargin: 14
                spacing: 4
                Text {
                    width: parent.width; wrapMode: Text.WordWrap
                    color: Theme.warn; font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontM; font.weight: Font.DemiBold
                    text: qsTranslate("UI", "⚠ The dongle is connected, but the controller isn't answering")
                }
                Text {
                    width: parent.width; wrapMode: Text.WordWrap
                    color: Theme.textDim; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                    text: qsTranslate("UI", "Turn the controller on. Changes you've made stay waiting and can be saved once it's back.")
                }
            }
        }

        // ---------------------------------------------- poll rate above 1000 Hz
        // Proton/Wine queue every controller report (one per SDL event, no
        // coalescing), so a fast pad with moving sticks makes Proton games lag
        // more and more (#21, measured: 0.35 s -> 12 s in 25 s at 8000 Hz inside
        // a game; flat at 1000 Hz). Native games are fine. A note, not a block.
        Rectangle {
            visible: win.activeDevice === "controller" && !hints.protonPollRateSeen
                     && bridge.pollRateIndex >= 0
                     && parseInt(bridge.pollRates[bridge.pollRateIndex]) > 1000
            Layout.fillWidth: true
            Layout.leftMargin: 20; Layout.rightMargin: 20; Layout.topMargin: 10
            implicitHeight: Math.max(pollNote.implicitHeight, pollGotIt.implicitHeight) + 20
            radius: Theme.radius
            color: Theme.card; border.color: Theme.cardBorder; border.width: 1
            RowLayout {
                anchors.fill: parent
                anchors.margins: 10; anchors.leftMargin: 14; anchors.rightMargin: 10
                spacing: 12
                Column {
                    id: pollNote
                    Layout.fillWidth: true
                    spacing: 4
                    Text {
                        width: parent.width; wrapMode: Text.WordWrap
                        color: Theme.text; font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontM; font.weight: Font.DemiBold
                        text: qsTranslate("UI", "Above 1000 Hz, Proton games can fall behind")
                    }
                    Text {
                        width: parent.width; wrapMode: Text.WordWrap
                        color: Theme.textDim; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                        text: qsTranslate("UI", "Native Linux games handle any rate. Games running through Proton or Wine can lag more and more while the sticks move, because Wine passes on every report one by one. For those, 1000 Hz is the safe choice.")
                    }
                }
                PillButton {
                    id: pollGotIt
                    Layout.alignment: Qt.AlignVCenter
                    label: qsTranslate("UI", "Got it")
                    onClicked: hints.protonPollRateSeen = true
                }
            }
        }

        // ---------------------------------------------- device-access banner
        // A controller was FOUND but can't be OPENED (permission / hidapi
        // backend). Without this, that state is an eternal "Searching…" with
        // every click a silent no-op (issue #1) — say what's wrong + the fix.
        Rectangle {
            visible: win.activeDevice === "controller" && bridge.accessProblem.length > 0
                     && !bridge.demoMode
            Layout.fillWidth: true
            Layout.leftMargin: 20; Layout.rightMargin: 20; Layout.topMargin: 10
            implicitHeight: accessCol.implicitHeight + 20
            radius: Theme.radius
            color: Theme.card; border.color: Theme.warn; border.width: 1
            Column {
                id: accessCol
                // the fix command for the diagnosed problem (udev vs hidapi
                // backend); NixOS gets declarative-config fixes for both
                readonly property string fixCmd: bridge.accessProblem === "needs-usb-lib"
                    ? "python3 -m pip install pyusb libusb-package"
                    : bridge.accessProblem === "mac-open" ? ""
                    : bridge.accessProblem === "backend"
                    ? (bridge.isNixos
                       ? "# use the community flake (builds hidapi with the hidraw backend):\nnix run codeberg:Epaphroditus/gamesir-linux-tools-nix"
                       : "HIDAPI_WITH_HIDRAW=1 pip install --user --force-reinstall --no-cache-dir --no-binary :all: hidapi")
                    : bridge.accessFixCommand
                anchors.left: parent.left; anchors.right: parent.right
                anchors.top: parent.top; anchors.margins: 10
                anchors.leftMargin: 14; anchors.rightMargin: 14
                spacing: 6
                Text {
                    width: parent.width; wrapMode: Text.WordWrap
                    color: Theme.warn; font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontM; font.weight: Font.DemiBold
                    text: bridge.accessProblem === "needs-usb-lib"
                          ? qsTranslate("UI", "⚠ Found your controller, but a library it needs isn't installed")
                          : bridge.accessProblem === "mac-open"
                          ? qsTranslate("UI", "⚠ Found your controller, but couldn't open it")
                          : bridge.accessProblem === "backend"
                          ? qsTranslate("UI", "⚠ Found your controller, but the Python hidapi library can't open it")
                          : qsTranslate("UI", "⚠ Found your controller, but Deadband isn't allowed to open it")
                }
                Text {
                    width: parent.width; wrapMode: Text.WordWrap
                    color: Theme.textDim; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                    text: bridge.accessProblem === "needs-usb-lib"
                          ? qsTranslate("UI", "On macOS this controller is reached over USB directly, which needs two small Python packages. Install them, then restart Deadband:")
                          : bridge.accessProblem === "mac-open"
                          ? qsTranslate("UI", "Another app may be using it: GameSir's own app, Steam, or a second copy of Deadband. Close it, then unplug and replug the controller.")
                          : bridge.accessProblem === "backend"
                          ? (bridge.isNixos
                             ? qsTranslate("UI", "Your hidapi is built with the libusb backend, which can't open hidraw devices. On NixOS, use an overridden hidapi build — details in Diagnostics:")
                             : qsTranslate("UI", "Your hidapi is built with the libusb backend, which can't open hidraw devices (the pip default when built from source). Rebuild it — the --no-cache-dir matters, or pip reuses the old libusb build. Prerequisites & details in Diagnostics:"))
                          : (bridge.isNixos
                             ? qsTranslate("UI", "On NixOS the rule comes from your configuration — add this (or use the community flake), rebuild, then replug:")
                             : qsTranslate("UI", "Run this once, then unplug and replug the controller:"))
                }
                Text {
                    visible: accessCol.fixCmd.length > 0
                    width: parent.width; wrapMode: Text.WrapAnywhere
                    color: Theme.text; font.family: "monospace"; font.pixelSize: Theme.fontS
                    text: accessCol.fixCmd
                }
                Row {
                    spacing: 8
                    PillButton {
                        visible: accessCol.fixCmd.length > 0
                        label: qsTranslate("UI", "Copy command")
                        onClicked: bridge.copyText(accessCol.fixCmd)
                    }
                    PillButton {
                        label: qsTranslate("UI", "Diagnostics…")
                        onClicked: { diagWin.show(); diagWin.raise(); bridge.runDiagnostics() }
                    }
                }
            }
        }

        // --------------------------------------------------------- content
        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true

          Item {                                    // ---- controller content ----
            id: ctrlContent
            anchors.fill: parent
            visible: win.activeDevice === "controller"

            // Buttons tab (front page): live controller + remap + reset.
            ButtonsPage {
                anchors.fill: parent
                visible: win.tabs[win.currentTab] === "Rebinds"
            }

            // Vibration tab.
            VibrationPage {
                anchors.fill: parent
                visible: win.tabs[win.currentTab] === "Vibration"
            }

            // Sticks tab.
            AxisConfigPage {
                anchors.fill: parent
                visible: win.tabs[win.currentTab] === "Sticks"
                isStick: true
                sideKeys: [[qsTranslate("UI", "Left Stick"), "st"], [qsTranslate("UI", "Right Stick"), "rs"]]
            }

            // Triggers tab.
            AxisConfigPage {
                anchors.fill: parent
                visible: win.tabs[win.currentTab] === "Triggers"
                isStick: false
                sideKeys: [[qsTranslate("UI", "Left Trigger"), "lt"], [qsTranslate("UI", "Right Trigger"), "rt"]]
            }

            // Lights tab. Only the Cyclone's keyframe/palette RGB is wired up; other
            // models (e.g. the 8K's mode/brightness/home-ring) get a placeholder
            // until their lighting page is built, so the Cyclone controls never
            // drive a controller with a different lighting layout.
            LightsPage {
                anchors.fill: parent
                visible: win.tabs[win.currentTab] === "Lights" && bridge.lightingStyle === "cyclone_keyframe"
            }
            Lights8kPage {
                anchors.fill: parent
                visible: win.tabs[win.currentTab] === "Lights" && bridge.lightingStyle === "simple_8k"
            }
            Item {
                anchors.fill: parent
                visible: win.tabs[win.currentTab] === "Lights" && bridge.lightingStyle === "none"
                Card {
                    anchors.centerIn: parent
                    width: 440
                    title: qsTranslate("UI", "Lighting")
                    Text {
                        width: parent.width
                        wrapMode: Text.WordWrap
                        text: qsTranslate("UI", "This controller has no app-configurable lighting.")
                        color: Theme.textDim
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontM
                    }
                }
            }

            // Macros tab — per-paddle macro editor (Cyclone L4/R4, 8K adds L5/R5).
            MacroPage {
                anchors.fill: parent
                visible: win.tabs[win.currentTab] === "Macros" && bridge.hasMacros
            }
            Item {
                anchors.fill: parent
                visible: win.tabs[win.currentTab] === "Macros" && !bridge.hasMacros
                Card {
                    anchors.centerIn: parent
                    width: 440
                    title: qsTranslate("UI", "Macros")
                    Text {
                        width: parent.width
                        wrapMode: Text.WordWrap
                        text: qsTranslate("UI", "This controller has no app-configurable macros.")
                        color: Theme.textDim
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontM
                    }
                }
            }

            // Motion tab — gyro Aim/Tilt editor for models that have it (8K); a
            // placeholder for models whose motion isn't reverse-engineered.
            MotionPage {
                anchors.fill: parent
                visible: win.tabs[win.currentTab] === "Motion" && bridge.hasMotion
            }
            Item {
                anchors.fill: parent
                visible: win.tabs[win.currentTab] === "Motion" && !bridge.hasMotion
                Card {
                    anchors.centerIn: parent
                    width: 440
                    title: qsTranslate("UI", "Motion")
                    Text {
                        width: parent.width
                        wrapMode: Text.WordWrap
                        text: qsTranslate("UI", "This controller has no app-configurable motion / gyro.")
                        color: Theme.textDim
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontM
                    }
                }
            }

            G7DevicePage {
                anchors.fill: parent
                visible: win.tabs[win.currentTab] === "Device" && bridge.isG7Pro
            }

            Rectangle {
                id: g7ReleasedOverlay
                anchors.fill: parent; z: 100
                visible: bridge.hasConfigSession && !bridge.configClaimed
                color: Qt.rgba(Theme.bg.r, Theme.bg.g, Theme.bg.b, 0.92)
                // an explicit phase from the reader, not parsed from the text
                readonly property bool claimInProgress: bridge.configPhase === "claiming"
                readonly property bool claimFailed: bridge.configPhase === "failed"
                Card {
                    anchors.centerIn: parent; width: 460
                    title: g7ReleasedOverlay.claimInProgress
                           ? qsTranslate("UI", "Preparing controller")
                           : g7ReleasedOverlay.claimFailed
                           ? qsTranslate("UI", "Couldn't configure controller")
                           : qsTranslate("UI", "Controller released to games")
                    Text {
                        width: parent.width; wrapMode: Text.WordWrap
                        text: g7ReleasedOverlay.claimInProgress
                              ? bridge.configStatus
                              : g7ReleasedOverlay.claimFailed
                              ? bridge.configStatus + qsTranslate("UI", "\n\nDeadband will retry when you choose Configure controller.")
                              : qsTranslate("UI", "Configuration needs temporary exclusive access to the controller or dongle. Deadband restores xpad whenever you release it.")
                        color: Theme.textDim; font.family: Theme.fontFamily; font.pixelSize: Theme.fontM
                    }
                    PillButton {
                        visible: !g7ReleasedOverlay.claimInProgress
                        label: g7ReleasedOverlay.claimFailed ? qsTranslate("UI", "Retry") : qsTranslate("UI", "Configure controller")
                        onClicked: bridge.setConfigClaimed(true)
                    }
                }
            }
          }                                         // ---- end controller content ----

          Item {                                    // ---- mouse content ----
              anchors.fill: parent
              visible: win.activeDevice === "mouse"
              MousePage { anchors.fill: parent; visible: win.currentTab === 0 }
              MouseDpiPage { anchors.fill: parent; visible: win.currentTab === 1 }
              MouseMacrosPage { anchors.fill: parent; visible: win.currentTab === 2 }
          }
        }
    }

    // -------------------------------------------------- game profiles overlay
    Rectangle {
        anchors.fill: parent
        visible: win.gamesOpen
        color: Qt.rgba(0, 0, 0, 0.55)
        MouseArea { anchors.fill: parent; onClicked: win.gamesOpen = false }

        Rectangle {
            anchors.centerIn: parent
            width: Math.min(600, win.width - 40)
            height: Math.min(Math.round(win.height * 0.86), gamesBody.implicitHeight + 110)
            radius: Theme.radius
            color: Theme.card
            border.color: Theme.cardBorder; border.width: 1
            MouseArea { anchors.fill: parent }   // swallow clicks so they don't close

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 20
                spacing: 12
                Item {
                    Layout.fillWidth: true; implicitHeight: 26
                    Text {
                        anchors.left: parent.left; anchors.verticalCenter: parent.verticalCenter
                        text: qsTranslate("UI", "Game profiles"); color: Theme.text
                        font.family: Theme.fontFamily; font.pixelSize: Theme.fontL
                        font.weight: Font.DemiBold
                    }
                    Rectangle {
                        anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                        width: 26; height: 26; radius: 6
                        color: gamesCloseHov.hovered ? Theme.cardHover : "transparent"
                        Text { anchors.centerIn: parent; text: "✕"; color: Theme.textDim; font.pixelSize: 14 }
                        HoverHandler { id: gamesCloseHov }
                        TapHandler { onTapped: win.gamesOpen = false }
                    }
                }
                Rectangle { Layout.fillWidth: true; height: 1; color: Theme.cardBorder }
                QQC.ScrollView {
                    objectName: "gamesScroll"
                    id: gamesScroller
                    FastWheel { flick: gamesScroller.contentItem }
                    Layout.fillWidth: true; Layout.fillHeight: true
                    clip: true
                    contentWidth: availableWidth
                    QQC.ScrollBar.horizontal.policy: QQC.ScrollBar.AlwaysOff
                    Loader {
                        id: gamesBody
                        width: gamesScroller.availableWidth
                        active: win.hasGameProfiles
                        sourceComponent: GameProfilesSection { width: gamesBody.width }
                    }
                }
            }
        }
    }

    // -------------------------------------------------- settings overlay
    Rectangle {
        anchors.fill: parent
        visible: win.settingsOpen
        color: Qt.rgba(0, 0, 0, 0.55)
        MouseArea { anchors.fill: parent; onClicked: win.settingsOpen = false }

        Rectangle {
            id: panel
            anchors.centerIn: parent
            width: Math.min(720, win.width - 40)
            height: Math.min(Math.round(win.height * 0.86), 720)
            radius: Theme.radius
            color: Theme.card
            border.color: Theme.cardBorder; border.width: 1
            MouseArea { anchors.fill: parent }   // swallow clicks so they don't close

            component SectionHeader: Text {
                color: Theme.text; font.family: Theme.fontFamily
                font.pixelSize: Theme.fontM; font.weight: Font.DemiBold
            }
            component Divider: Rectangle { width: body.width; height: 1; color: Theme.cardBorder }

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 20
                spacing: 12

                // header (pinned above the scroll area)
                Item {
                    id: hdr
                    Layout.fillWidth: true; implicitHeight: 26
                    Text {
                        anchors.left: parent.left; anchors.verticalCenter: parent.verticalCenter
                        text: qsTranslate("UI", "Settings"); color: Theme.text
                        font.family: Theme.fontFamily; font.pixelSize: Theme.fontL
                        font.weight: Font.DemiBold
                    }
                    Rectangle {
                        anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                        width: 26; height: 26; radius: 6
                        color: closeHov.hovered ? Theme.cardHover : "transparent"
                        Text { anchors.centerIn: parent; text: "✕"; color: Theme.textDim; font.pixelSize: 14 }
                        HoverHandler { id: closeHov }
                        TapHandler { onTapped: win.settingsOpen = false }
                    }
                }
                Rectangle { Layout.fillWidth: true; height: 1; color: Theme.cardBorder }

                RowLayout {
                Layout.fillWidth: true; Layout.fillHeight: true
                spacing: 16
                Column {
                    objectName: "settingsSidebar"
                    Layout.alignment: Qt.AlignTop
                    Layout.preferredWidth: 132
                    spacing: 4
                    Repeater {
                        model: [qsTranslate("UI", "General"), qsTranslate("UI", "Look"),
                                qsTranslate("UI", "Devices"), qsTranslate("UI", "Help")]
                        delegate: Rectangle {
                            required property string modelData
                            required property int index
                            readonly property bool sel: win.settingsTab === index
                            width: 132; height: 34; radius: 8
                            color: sel ? Theme.accent : (tabHov.hovered ? Theme.cardHover : "transparent")
                            Behavior on color { ColorAnimation { duration: 120 } }
                            Text {
                                anchors.verticalCenter: parent.verticalCenter
                                anchors.left: parent.left; anchors.leftMargin: 12
                                anchors.right: parent.right; anchors.rightMargin: 8
                                elide: Text.ElideRight
                                text: modelData
                                color: parent.sel ? Theme.textOnAccent : Theme.textDim
                                font.family: Theme.fontFamily; font.pixelSize: Theme.fontM
                                font.weight: parent.sel ? Font.DemiBold : Font.Normal
                            }
                            HoverHandler { id: tabHov }
                            TapHandler { onTapped: { win.settingsTab = index; scroller.contentItem.contentY = 0 } }
                        }
                    }
                }
                Rectangle { Layout.fillHeight: true; Layout.preferredWidth: 1; color: Theme.cardBorder }
                QQC.ScrollView {
                    objectName: "settingsScroll"
                    id: scroller
                    FastWheel { flick: scroller.contentItem }
                    Layout.fillWidth: true; Layout.fillHeight: true
                    clip: true
                    contentWidth: availableWidth
                    QQC.ScrollBar.horizontal.policy: QQC.ScrollBar.AlwaysOff

                    Column {
                        id: body
                        width: scroller.availableWidth
                        spacing: 16

                        Column {
                            objectName: "settingsGroupGeneral"
                            width: body.width; spacing: 16
                            visible: win.settingsTab === 0
                            SectionHeader { text: qsTranslate("UI", "Language") }
                            DropdownButton {
                                objectName: "languageSelector"
                                label: "🌐"
                                model: i18n.languageNames
                                currentIndex: i18n.languageCodes.indexOf(i18n.language)
                                onActivated: index => i18n.setLanguage(i18n.languageCodes[index])
                            }

                            Divider {}

                            // ------------------------------------------ Startup and tray
                            SectionHeader { text: qsTranslate("UI", "Startup and tray") }
                            Row {
                                width: parent.width; spacing: 12
                                enabled: background.trayAvailable
                                opacity: enabled ? 1 : 0.45
                                ToggleSwitch {
                                    id: loginSw
                                    anchors.verticalCenter: parent.verticalCenter
                                    checked: background.startAtLogin
                                    onToggled: {
                                        var err = background.setStartAtLogin(loginSw.checked)
                                        loginSw.checked = background.startAtLogin
                                        startupError.text = err
                                    }
                                }
                                Text {
                                    width: parent.width - 60; wrapMode: Text.WordWrap
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: qsTranslate("UI", "Start Deadband when I log in. It starts in the system tray, without opening the window.")
                                    color: Theme.textDim; font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fontS
                                }
                            }
                            Row {
                                width: parent.width; spacing: 12
                                enabled: background.trayAvailable
                                opacity: enabled ? 1 : 0.45
                                ToggleSwitch {
                                    id: traySw
                                    anchors.verticalCenter: parent.verticalCenter
                                    checked: background.closeToTray
                                    onToggled: background.setCloseToTray(traySw.checked)
                                }
                                Text {
                                    width: parent.width - 60; wrapMode: Text.WordWrap
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: qsTranslate("UI", "Keep running in the tray when I close the window. A controller being configured is handed back to games while the window is closed.")
                                    color: Theme.textDim; font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fontS
                                }
                            }
                            Text {
                                id: startupError
                                visible: text.length > 0
                                width: parent.width; wrapMode: Text.WordWrap
                                color: Theme.warn; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                            }
                            Text {
                                visible: !background.trayAvailable
                                width: parent.width; wrapMode: Text.WordWrap
                                text: qsTranslate("UI", "Your desktop doesn't show tray icons, so these are off. On GNOME, the AppIndicator extension adds them.")
                                color: Theme.textFaint; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                            }

                            Divider {}

                            // ------------------------------------------ Demo mode
                            SectionHeader { text: qsTranslate("UI", "Demo mode") }
                            Row {
                                width: parent.width; spacing: 12
                                ToggleSwitch {
                                    id: demoSw
                                    anchors.verticalCenter: parent.verticalCenter
                                    checked: bridge.demoMode
                                    onToggled: bridge.setDemoMode(demoSw.checked)
                                }
                                Text {
                                    width: parent.width - 60; wrapMode: Text.WordWrap
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: qsTranslate("UI", "Preview one of each supported controller in software, with no hardware connected — pick a model from the top-bar selector. Ignores real controllers while on; turns off on restart.")
                                    color: Theme.textDim; font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fontS
                                }
                            }

                        }

                        Column {
                            objectName: "settingsGroupLook"
                            width: body.width; spacing: 16
                            visible: win.settingsTab === 1
                            // ------------------------------------------ Appearance
                            SectionHeader { text: qsTranslate("UI", "Appearance") }
                            Flow {
                                width: parent.width; spacing: 8
                                Text {
                                    text: qsTranslate("UI", "Density"); color: Theme.textDim
                                    height: 30; verticalAlignment: Text.AlignVCenter
                                    font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                                }
                                Repeater {
                                    model: [[qsTranslate("UI", "Compact"), "compact"],
                                            [qsTranslate("UI", "Comfortable"), "comfortable"],
                                            [qsTranslate("UI", "Cozy"), "cozy"]]
                                    delegate: PillButton {
                                        required property var modelData
                                        label: modelData[0]
                                        highlight: Theme.density === modelData[1]
                                        onClicked: win.setDensity(modelData[1])
                                    }
                                }
                            }


                            Divider {}


                            // ------------------------------------------ Theme colors
                            Item {
                                width: body.width; height: themeHdr.height
                                SectionHeader { id: themeHdr; text: qsTranslate("UI", "Theme") }
                                PillButton {
                                    anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                                    label: qsTranslate("UI", "Reset colors"); onClicked: win.resetTheme()
                                }
                            }
                            Text {
                                text: qsTranslate("UI", "Presets"); color: Theme.textDim; topPadding: 2
                                font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                            }
                            Flow {
                                width: parent.width; spacing: 8
                                Repeater {
                                    model: Theme.presets
                                    delegate: PillButton {
                                        required property var modelData
                                        label: modelData.name
                                        onClicked: win.applyPreset(modelData.colors)
                                    }
                                }
                                PillButton { label: qsTranslate("UI", "Import…"); onClicked: importThemeDialog.open() }
                                PillButton {
                                    label: qsTranslate("UI", "Export…")
                                    onClicked: exportThemeDialog.openFor("Deadband theme")
                                }
                            }
                            Text {
                                visible: win.themeFileStatus.length > 0
                                width: parent.width; wrapMode: Text.WordWrap
                                text: win.themeFileStatus
                                color: win.themeFileError ? Theme.warn : Theme.ok
                                font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                            }
                            Text {
                                text: qsTranslate("UI", "Custom colors"); color: Theme.textDim; topPadding: 4
                                font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                            }
                            Flow {
                                width: parent.width; spacing: 14
                                Repeater {
                                    model: Theme.themeKeys
                                    delegate: ColorField {
                                        required property var modelData
                                        width: 168
                                        label: modelData.label
                                        value: Theme[modelData.key]
                                        onPicked: function (c) { win.setThemeColor(modelData.key, c) }
                                    }
                                }
                            }

                            Divider {}

                            // ------------------------------------------ Background
                            SectionHeader { text: qsTranslate("UI", "Background") }
                            Loader {                         // the tiles exist only while Settings is open
                                width: parent.width
                                active: win.settingsOpen
                                sourceComponent: PatternPicker {}
                            }
                            Text {
                                width: parent.width; wrapMode: Text.WordWrap
                                text: qsTranslate("UI", "Use a PNG, JPEG, animated GIF — or a WEBM/MP4 video (played muted on loop) — behind the app. The dim slider keeps cards and text readable over busy media.")
                                color: Theme.textDim; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                            }
                            Row {
                                width: parent.width; spacing: 8
                                PillButton { label: qsTranslate("UI", "Choose…"); onClicked: bgDialog.open() }
                                PillButton {
                                    label: qsTranslate("UI", "Clear"); visible: win.bgShowsImage
                                    onClicked: appearance.bgImage = ""
                                }
                            }
                            Text {
                                visible: win.bgShowsImage
                                width: parent.width; elide: Text.ElideMiddle
                                text: "▸ " + decodeURIComponent(("" + appearance.bgImage).split('/').pop())
                                color: Theme.textFaint; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                            }
                            // fill mode + dim (only meaningful once an image is set)
                            Row {
                                visible: win.bgShowsImage
                                width: parent.width; spacing: 8
                                Text {
                                    text: qsTranslate("UI", "Fit"); color: Theme.textDim; width: 72
                                    anchors.verticalCenter: parent.verticalCenter
                                    font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                                }
                                Repeater {
                                    model: [[qsTranslate("UI", "Crop"), "crop"], [qsTranslate("UI", "Fit"), "fit"],
                                            [qsTranslate("UI", "Stretch"), "stretch"], [qsTranslate("UI", "Tile"), "tile"]]
                                    delegate: PillButton {
                                        required property var modelData
                                        label: modelData[0]
                                        highlight: appearance.bgFill === modelData[1]
                                        onClicked: appearance.bgFill = modelData[1]
                                    }
                                }
                            }
                            Row {
                                visible: win.bgShowsImage
                                width: parent.width; spacing: 8
                                Text {
                                    text: qsTranslate("UI", "Dim"); color: Theme.textDim; width: 72
                                    anchors.verticalCenter: parent.verticalCenter
                                    font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                                }
                                AccentSlider {
                                    width: parent.width - 130
                                    anchors.verticalCenter: parent.verticalCenter
                                    from: 0; to: 1; integer: false; value: appearance.bgDim
                                    onMoved: function (v) { appearance.bgDim = v }
                                }
                                Text {
                                    text: Math.round(appearance.bgDim * 100) + "%"
                                    color: Theme.textDim; width: 40
                                    anchors.verticalCenter: parent.verticalCenter
                                    horizontalAlignment: Text.AlignRight
                                    font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                                }
                            }

                            Divider {}

                            // ------------------------------------------ Controller picture
                            SectionHeader { text: qsTranslate("UI", "Controller picture") }
                            Text {
                                width: parent.width; wrapMode: Text.WordWrap
                                text: bridge.controllerName === ""
                                    ? qsTranslate("UI", "Connect a controller (or turn on demo mode) to give it your own picture.")
                                    : qsTranslate("UI", "Swap the drawn %1 for your own picture. Deadband stretches it over the outline and draws the buttons on top, so start from the template to line things up; a PNG with a transparent background works best. Each controller model keeps its own picture, on this computer only.").arg(bridge.controllerName)
                                color: Theme.textDim; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                            }
                            Row {
                                visible: bridge.controllerName !== ""
                                width: parent.width; spacing: 8
                                PillButton { label: qsTranslate("UI", "Choose…"); onClicked: ctrlPicDialog.open() }
                                PillButton { label: qsTranslate("UI", "Save template…"); onClicked: ctrlTemplateDialog.openFor(bridge.controllerName + " template") }
                                PillButton {
                                    label: qsTranslate("UI", "Clear")
                                    visible: !!Theme.ctrlPictures[bridge.controllerName]
                                    onClicked: win.setControllerPicture(bridge.controllerName, "")
                                }
                            }
                            Text {
                                visible: bridge.controllerName !== "" && !!Theme.ctrlPictures[bridge.controllerName]
                                width: parent.width; elide: Text.ElideMiddle
                                text: "▸ " + decodeURIComponent(("" + (Theme.ctrlPictures[bridge.controllerName] || ""))
                                                                    .split('/').pop())
                                      + (previewView.customPicture !== "" && !previewView.pictureShown
                                         ? qsTranslate("UI", "  (can't be opened, showing the drawing)") : "")
                                color: Theme.textFaint; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                            }
                            Text {
                                visible: win.pictureStatus !== ""
                                text: win.pictureStatus
                                color: Theme.textDim; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                            }
                            Item {
                                visible: bridge.controllerName !== ""
                                width: Math.min(parent.width, 360); height: previewView.height
                                ControllerView { id: previewView; width: parent.width; height: width / aspect }
                            }

                        }

                        Column {
                            objectName: "settingsGroupDevices"
                            width: body.width; spacing: 16
                            visible: win.settingsTab === 2
                            // ------------------------------------------ Backup & Restore
                            SectionHeader { text: qsTranslate("UI", "Controllers") }
                            Text {
                                width: parent.width; wrapMode: Text.WordWrap
                                text: qsTranslate("UI", "Name each device so the picker shows \"Black\" instead of \"Cyclone 2 #1\". Names are remembered per USB port — identical models are indistinguishable to the computer, so moving a dongle to another port leaves its name behind.")
                                color: Theme.textDim
                                font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                            }
                            Column {
                                width: parent.width
                                spacing: 8
                                Text {
                                    visible: bridge.controllers.length === 0
                                    text: qsTranslate("UI", "Nothing connected.")
                                    color: Theme.textFaint
                                    font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                                }
                                Repeater {
                                    model: bridge.controllers
                                    delegate: Column {
                                        id: ctrlRow
                                        required property var modelData
                                        width: parent.width
                                        spacing: 6
                                      Row {
                                        width: parent.width
                                        spacing: 10
                                        ConnIcon {
                                            anchors.verticalCenter: parent.verticalCenter
                                            wired: modelData.wired
                                            live: modelData.live
                                            tint: modelData.live ? Theme.text : Theme.warn
                                        }
                                        Column {
                                            anchors.verticalCenter: parent.verticalCenter
                                            width: 168
                                            Text {
                                                text: modelData.label
                                                color: Theme.text
                                                font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                                            }
                                            Text {
                                                // the port IS the key, so show it rather than
                                                // implying the name is bound to the hardware
                                                text: qsTranslate("UI", "port ") + modelData.port +
                                                      (modelData.supported === false
                                                       ? " — " + qsTranslate("UI", "not supported yet")
                                                       : (modelData.live ? "" : " — " + modelData.status))
                                                color: modelData.live ? Theme.textFaint : Theme.warn
                                                font.family: Theme.fontFamily; font.pixelSize: Theme.fontS - 1
                                            }
                                        }
                                        QQC.TextField {
                                            anchors.verticalCenter: parent.verticalCenter
                                            width: 150
                                            text: win.nameFor(modelData.id)
                                            placeholderText: qsTranslate("UI", "name…")
                                            color: Theme.text
                                            font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                                            background: Rectangle {
                                                color: Theme.button; radius: Theme.radiusSm
                                                border.color: Theme.cardBorder; border.width: 1
                                            }
                                            onEditingFinished: win.setControllerName(modelData.id, text)
                                        }
                                        PillButton {
                                            // G7 Pro firmware 2.55 (#88): opt-in, 109b/109c only
                                            visible: !!modelData.g7Handoff
                                            anchors.verticalCenter: parent.verticalCenter
                                            label: qsTranslate("UI", "Firmware 2.55…")
                                            onClicked: {
                                                handoffBox.installed = bridge.g7HandoffInstalled()
                                                handoffBox.commands = bridge.g7HandoffCommands(!handoffBox.installed)
                                                handoffBox.visible = !handoffBox.visible
                                            }
                                        }
                                      }
                                        Column {
                                            id: handoffBox
                                            property bool installed: false
                                            property string commands: ""
                                            visible: false
                                            width: parent.width
                                            spacing: 6
                                            Text {
                                                width: parent.width; wrapMode: Text.WordWrap
                                                color: Theme.textDim
                                                font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                                                text: handoffBox.installed
                                                    ? qsTranslate("UI", "The xpad hand-off for this G7 Pro is installed: xpad is kept off it, a helper sends it to its game mode when it connects, and Deadband does the same when it lets go. To undo it, run this, then replug the controller:")
                                                    : qsTranslate("UI", "On firmware 2.55, the kernel's xpad driver takes this G7 Pro out of its configuration mode as soon as it connects, so Deadband can't open it. This keeps xpad off this controller only (3537:109b and 109c) and installs a small helper that sends it to its game mode instead, unless Deadband is configuring it. Other controllers keep xpad. Deadband won't run anything itself; to install it, run this:")
                                            }
                                            Text {
                                                width: parent.width; wrapMode: Text.WrapAnywhere
                                                color: Theme.text; font.family: "monospace"; font.pixelSize: Theme.fontS
                                                text: handoffBox.commands
                                            }
                                            Text {
                                                visible: bridge.isNixos
                                                width: parent.width; wrapMode: Text.WordWrap
                                                color: Theme.warn
                                                font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                                                text: qsTranslate("UI", "On NixOS /etc/udev/rules.d is generated: add the two rules through services.udev.packages instead (with the helper's path changed to a store path).")
                                            }
                                            PillButton {
                                                label: qsTranslate("UI", "Copy commands")
                                                onClicked: bridge.copyText(handoffBox.commands)
                                            }
                                        }
                                    }
                                }
                            }

                            Divider { visible: (!bridge.remapOnly || bridge.seFullView) && bridge.backupSupported }   // else two stack
                            SectionHeader { visible: (!bridge.remapOnly || bridge.seFullView) && bridge.backupSupported; text: qsTranslate("UI", "Backup & Restore") }
                            BackupPanel { visible: (!bridge.remapOnly || bridge.seFullView) && bridge.backupSupported; width: parent.width }

                            Divider { visible: mouse.present }
                            SectionHeader { visible: mouse.present; text: qsTranslate("UI", "Mouse backup (G502 X)") }
                            MouseBackupPanel { visible: mouse.present; width: parent.width }

                        }

                        Column {
                            objectName: "settingsGroupHelp"
                            width: body.width; spacing: 16
                            visible: win.settingsTab === 3
                            // ------------------------------------------ Controller tests
                            SectionHeader { text: qsTranslate("UI", "Controller tests") }
                            Text {
                                width: parent.width; wrapMode: Text.WordWrap
                                text: qsTranslate("UI", "Check for stick drift, double-clicking buttons and uneven input timing. The tests only watch input; nothing is changed on the controller.")
                                color: Theme.textDim
                                font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                            }
                            Flow {
                                width: parent.width
                                spacing: 8
                                PillButton {
                                    label: qsTranslate("UI", "Sticks…")
                                    onClicked: { win.settingsOpen = false; stickTester.show(); stickTester.raise(); stickTester.requestActivate() }
                                }
                                PillButton {
                                    label: qsTranslate("UI", "Buttons…")
                                    onClicked: { win.settingsOpen = false; buttonTester.show(); buttonTester.raise(); buttonTester.requestActivate() }
                                }
                                PillButton {
                                    label: qsTranslate("UI", "Input timing…")
                                    onClicked: { win.settingsOpen = false; timingTester.show(); timingTester.raise(); timingTester.requestActivate() }
                                }
                            }

                            Divider {}

                            // ------------------------------------------ Diagnostics
                            SectionHeader { text: qsTranslate("UI", "Help & Diagnostics") }
                            Text {
                                width: parent.width; wrapMode: Text.WordWrap
                                text: qsTranslate("UI", "Something not working? Diagnostics checks whether Deadband can actually open your devices and tells you how to fix it — with a report you can paste into a GitHub issue.")
                                color: Theme.textDim
                                font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                            }
                            PillButton {
                                label: qsTranslate("UI", "🩺 Open diagnostics…")
                                onClicked: { diagWin.show(); diagWin.raise() }
                            }
                        }
                    }
                }
                }
            }
        }
    }

    // Diagnostics window (Settings → Help & Diagnostics, or the access banner).
    // A separate top-level window; hidden until shown, auto-runs on first open.
    DiagnosticsWindow { id: diagWin }
    // Controller tests (Settings → Controller tests): separate windows, input only.
    StickTester { id: stickTester }
    ButtonTester { id: buttonTester }
    ReportTimingTester { id: timingTester }

    // Transient toast: read-back result of the last "Save to Profile" (Apply).
    // Confirms an edit actually landed on the hardware (vs. a silently-dropped
    // vendor write) — the answer to "I can't tell if it's applying".
    Rectangle {
        id: applyToast
        property bool ok: bridge.applyStatus.indexOf("✓") >= 0
        property bool busy: bridge.applyStatus.endsWith("…")   // any in-progress message
        visible: bridge.applyStatus.length > 0
        z: 9999
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 24
        radius: Theme.radius
        implicitWidth: toastText.implicitWidth + 34
        implicitHeight: 40
        color: Theme.card
        border.width: 1
        border.color: applyToast.busy ? Theme.cardBorder
                                       : (applyToast.ok ? Theme.ok : Theme.warn)
        Text {
            id: toastText
            anchors.centerIn: parent
            text: bridge.applyStatus
            color: applyToast.busy ? Theme.textDim
                                   : (applyToast.ok ? Theme.ok : Theme.warn)
            font.family: Theme.fontFamily; font.pixelSize: Theme.fontM
            font.weight: Font.DemiBold
        }
        // Auto-hide the settled result after a few seconds ("Applying…" stays
        // until the verify replaces it).
        Timer {
            id: toastTimer; interval: 4500
            onTriggered: bridge.clearApplyStatus()
        }
        Connections {
            target: bridge
            function onApplyStatusChanged() {
                if (bridge.applyStatus.length > 0 && !applyToast.busy)
                    toastTimer.restart()
                else
                    toastTimer.stop()
            }
        }
    }

    // Same, for the MOUSE Apply — read-back result of the last staged write. Sits
    // above the mouse pending bar so a failed apply is no longer a silent no-op.
    Rectangle {
        id: mouseToast
        property bool ok: mouse.applyStatus.indexOf("✓") >= 0
        property bool busy: mouse.applyStatus.endsWith("…")    // any in-progress message
        visible: win.activeDevice === "mouse" && mouse.applyStatus.length > 0
        z: 9999
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 92
        radius: Theme.radius
        implicitWidth: Math.min(win.width - 60, mouseToastText.implicitWidth + 34)
        implicitHeight: 40
        color: Theme.card
        border.width: 1
        border.color: mouseToast.busy ? Theme.cardBorder
                                      : (mouseToast.ok ? Theme.ok : Theme.warn)
        Text {
            id: mouseToastText
            anchors.centerIn: parent; width: parent.width - 24
            horizontalAlignment: Text.AlignHCenter; elide: Text.ElideRight
            text: mouse.applyStatus
            color: mouseToast.busy ? Theme.textDim
                                   : (mouseToast.ok ? Theme.ok : Theme.warn)
            font.family: Theme.fontFamily; font.pixelSize: Theme.fontM
            font.weight: Font.DemiBold
        }
        Timer { id: mouseToastTimer; interval: 4500; onTriggered: mouse.clearApplyStatus() }
        Connections {
            target: mouse
            function onApplyStatusChanged() {
                if (mouse.applyStatus.length > 0 && !mouseToast.busy)
                    mouseToastTimer.restart()
                else
                    mouseToastTimer.stop()
            }
        }
    }
}
