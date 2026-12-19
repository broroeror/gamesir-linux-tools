import QtQuick
import QtQuick.Controls as QQC
import QtQuick.Layouts
import App 1.0

// Mouse macros tab, modelled on the controller MacroPage. LEFT: the sequence with a
// generic "+ Add event" (+ ⏺ Record). RIGHT: a dense grouped button picker (which
// button's macro) and — always visible, greyed until a
// step is selected — the step editor, where you choose WHAT the step does
// (Key / Click / Scroll / Media / Text) and its target inline (the keyboard is a
// popout to keep the panel clean). A Playback card picks Once / While held /
// Toggle; Toggle needs another button set to Stop macros, since the mouse can't
// stop a repeating macro from the button that started it (G HUB's one-button
// toggle runs on the PC). Everything sits in a FitScroll so the panels fit
// the window; edits stage the macro on that button (debounced) into the shared queue.
Item {
    id: page

    property int btn: -1
    property var steps: []
    property string mode: "once"     // once | hold (while held) | toggle (until Stop macros) | pctoggle (Deadband plays it)
    property string toggleProblem: ""   // why a pctoggle can't play here ('' = fine)
    onModeChanged: if (mode === "pctoggle") toggleProblem = mouse.pcToggleProblem()
    property real speed: 1.0        // playback multiplier, higher = faster
    property int sel: -1
    property var clip: null
    property bool unreadable: false  // a saved macro the editor can't show (made elsewhere)

    readonly property var speedSteps: [0.5, 0.75, 1.0, 1.25, 1.5, 2.0]
    function speedLabel(v) { return (Math.round(v * 100) / 100) + "\u00d7" }
    function cycleSpeed() {
        var i = page.speedSteps.indexOf(page.speed)
        page.speed = page.speedSteps[(i < 0 ? 2 : i + 1) % page.speedSteps.length]
        page.touch()
    }

    readonly property var clickNames: ({ 1: qsTranslate("UI", "Left Click"), 2: qsTranslate("UI", "Right Click"), 3: qsTranslate("UI", "Middle Click"), 4: qsTranslate("UI", "Back"), 5: qsTranslate("UI", "Forward") })
    readonly property bool committedMacro: page.btn >= 0
        && (mouse.bindings[String(page.btn)] === "Macro" || mouse.bindings[String(page.btn)] === "Toggle macro")
    readonly property string curType: (page.sel >= 0 && page.sel < page.steps.length) ? page.steps[page.sel].t : ""
    readonly property bool hasSel: page.sel >= 0 && page.sel < page.steps.length

    // ---- load / persist ----------------------------------------------------
    // what's staged for this button, else what's saved on the mouse
    function seed() {
        var m = page.btn >= 0 ? mouse.stagedMacro(page.btn) : ({})
        if (!(m && m.steps) && page.btn >= 0) m = mouse.savedMacro(page.btn)
        page.unreadable = !!(m && m.unreadable)
        page.steps = (m && m.steps) ? m.steps.map(function (s) { return Object.assign({}, s) }) : []
        page.mode = (m && m.mode) ? m.mode : ((m && m.repeat === true) ? "hold" : "once")
        page.speed = (m && m.speed) ? m.speed : 1.0
        page.sel = page.steps.length ? 0 : -1
    }
    Component.onCompleted: {
        if (page.btn < 0 && mouse.buttonList.length) page.btn = mouse.buttonList[0].index
        seed(); mouse.probeMacroSlots()
    }
    onBtnChanged: seed()
    // the mouse read finished: show its saved macro, unless this button is being edited
    Connections {
        target: mouse
        function onBindingsChanged() {
            if (page.btn >= 0 && !stageTimer.running && !mouse.stagedMacro(page.btn).steps) page.seed()
        }
    }
    onVisibleChanged: if (visible) { seed(); mouse.probeMacroSlots() }

    Timer { id: stageTimer; interval: 250; onTriggered: page.restage() }
    function touch() { page.steps = page.steps.slice(); stageTimer.restart() }
    function restage() {
        if (page.btn < 0) return
        if (page.steps.length)
            mouse.stageMacro(page.btn, JSON.stringify({ steps: page.steps, mode: page.mode,
                                                        speed: page.speed }))
        else
            mouse.unstageItem("macro:" + page.btn)
    }

    function addStep(s) { var a = page.steps.slice(); a.push(s); page.steps = a; page.sel = a.length - 1; stageTimer.restart() }
    function addEvent() { addStep({ t: "click", button: 1, hold: 0, delay: 30 }) }   // generic default step
    function removeStep(i) {
        var a = page.steps.slice(); a.splice(i, 1); page.steps = a
        if (page.sel >= a.length) page.sel = a.length - 1
        stageTimer.restart()
    }
    // the button that stops a Toggle macro: one set to Stop macros, staged or saved
    function isStopButton(i) {
        return mouse.pending["default:" + i] === "Stop macros"
               || (mouse.pending["default:" + i] === undefined && mouse.bindings[String(i)] === "Stop macros")
    }
    readonly property bool hasStopButton: {
        var _deps = [mouse.pending, mouse.bindings]
        for (var j = 0; j < mouse.buttonList.length; j++)
            if (page.isStopButton(mouse.buttonList[j].index)) return true
        return false
    }

    function setField(i, key, val) { if (i >= 0 && i < page.steps.length) { page.steps[i][key] = val; touch() } }
    function setMedia(i, code, name) { if (i >= 0) { page.steps[i].code = code; page.steps[i].name = name; touch() } }
    function setType(i, t) {
        if (i < 0 || i >= page.steps.length) return
        var s = page.steps[i], hold = s.hold || 0, delay = s.delay || 30, n
        if (t === "key") n = { t: "key", combo: s.combo || "a", hold: hold, delay: delay }
        else if (t === "click") n = { t: "click", button: s.button || 1, hold: hold, delay: delay }
        else if (t === "scroll") n = { t: "scroll", delta: s.delta || 1, delay: delay }
        else if (t === "media") n = { t: "media", code: s.code || mouse.mediaActions[0].code, name: s.name || mouse.mediaActions[0].name, delay: delay }
        else if (t === "text") n = { t: "text", text: s.text || "", delay: delay }
        else return
        var a = page.steps.slice(); a[i] = n; page.steps = a; touch()
    }
    function move(dir) {
        var j = page.sel + dir
        if (page.sel < 0 || j < 0 || j >= page.steps.length) return
        var a = page.steps.slice(); var t = a[page.sel]; a[page.sel] = a[j]; a[j] = t
        page.steps = a; page.sel = j; stageTimer.restart()
    }
    function copyStep() { if (page.sel >= 0) page.clip = Object.assign({}, page.steps[page.sel]) }
    function pasteStep() {
        if (!page.clip) return
        var a = page.steps.slice(); a.splice(page.sel + 1, 0, Object.assign({}, page.clip))
        page.steps = a; page.sel = page.sel + 1; stageTimer.restart()
    }
    function duplicate() {
        if (page.sel < 0) return
        var a = page.steps.slice(); a.splice(page.sel + 1, 0, Object.assign({}, a[page.sel]))
        page.steps = a; page.sel = page.sel + 1; stageTimer.restart()
    }

    function titleCombo(c) {
        return ("" + c).split("+").map(function (p) { return p.length ? p[0].toUpperCase() + p.slice(1) : p }).join("+")
    }
    function stepLabel(s) {
        if (s.t === "key")    return page.titleCombo(s.combo)
        if (s.t === "click")  return page.clickNames[s.button] || (qsTranslate("UI", "Mouse ") + s.button)
        if (s.t === "scroll") return qsTranslate("UI", "Scroll ") + (s.delta >= 0 ? "↑" : "↓")
        if (s.t === "media")  return s.name || qsTranslate("UI", "Media")
        if (s.t === "text")   return "“" + s.text + "”"
        return ""
    }
    readonly property bool selTimed: page.curType === "key" || page.curType === "click"
    function stepTiming(s) {
        if (s.t === "key" || s.t === "click") return (s.hold || 0) + " / " + (s.delay || 0) + " ms"
        return (s.delay || 0) + " ms"
    }
    function curCombo() { return page.curType === "key" ? page.titleCombo(page.steps[page.sel].combo) : "" }

    // ---- keystroke recording ----------------------------------------------
    property bool recording: false
    property real recDownTime: 0
    property string recDownCombo: ""
    property real recPrevUp: 0
    property int recCount: 0
    function isModifierKey(k) {
        return k === Qt.Key_Control || k === Qt.Key_Shift || k === Qt.Key_Alt || k === Qt.Key_Meta
            || k === Qt.Key_Super_L || k === Qt.Key_Super_R || k === Qt.Key_AltGr
    }
    function keyName(event) {
        var k = event.key
        if (k >= Qt.Key_A && k <= Qt.Key_Z) return String.fromCharCode(k).toLowerCase()
        if (k >= Qt.Key_0 && k <= Qt.Key_9) return String.fromCharCode(k)
        if (k >= Qt.Key_F1 && k <= Qt.Key_F24) return "f" + (k - Qt.Key_F1 + 1)
        var m = {}
        m[Qt.Key_Space] = "space"; m[Qt.Key_Return] = "enter"; m[Qt.Key_Enter] = "enter"
        m[Qt.Key_Tab] = "tab"; m[Qt.Key_Backspace] = "backspace"; m[Qt.Key_Delete] = "delete"
        m[Qt.Key_Home] = "home"; m[Qt.Key_End] = "end"; m[Qt.Key_PageUp] = "pageup"; m[Qt.Key_PageDown] = "pagedown"
        m[Qt.Key_Insert] = "insert"; m[Qt.Key_Left] = "left"; m[Qt.Key_Right] = "right"; m[Qt.Key_Up] = "up"; m[Qt.Key_Down] = "down"
        m[Qt.Key_CapsLock] = "capslock"; m[Qt.Key_Print] = "printscreen"; m[Qt.Key_ScrollLock] = "scrolllock"; m[Qt.Key_Pause] = "pause"
        if (m[k] !== undefined) return m[k]
        if (event.text && event.text.length === 1 && event.text.charCodeAt(0) >= 0x20) return event.text.toLowerCase()
        return ""
    }
    function comboFromEvent(event) {
        var base = page.keyName(event)
        if (!base) return ""
        var p = ""
        if (event.modifiers & Qt.ControlModifier) p += "ctrl+"
        if (event.modifiers & Qt.ShiftModifier && base.length !== 1) p += "shift+"
        if (event.modifiers & Qt.AltModifier) p += "alt+"
        if (event.modifiers & Qt.MetaModifier) p += "meta+"
        return p + base
    }
    function startRecord() { page.recPrevUp = 0; page.recDownCombo = ""; page.recCount = 0; page.recording = true; capture.forceActiveFocus() }
    function stopRecord() {
        if (page.recDownCombo) { addStep({ t: "key", combo: page.recDownCombo, hold: 0, delay: 0 }); page.recDownCombo = "" }
        page.recording = false
    }
    function recPress(event) {
        if (event.isAutoRepeat) return
        if (event.key === Qt.Key_Escape) { page.stopRecord(); return }
        if (page.isModifierKey(event.key)) return
        var combo = page.comboFromEvent(event)
        if (!combo) return
        if (page.recDownCombo) addStep({ t: "key", combo: page.recDownCombo, hold: 0, delay: 0 })
        if (page.steps.length && page.recPrevUp)
            page.setField(page.steps.length - 1, "delay", Math.max(0, Math.min(5000, Math.round(Date.now() - page.recPrevUp))))
        page.recDownTime = Date.now(); page.recDownCombo = combo
    }
    function recRelease(event) {
        if (event.isAutoRepeat || page.isModifierKey(event.key) || !page.recDownCombo) return
        addStep({ t: "key", combo: page.recDownCombo, hold: Math.max(0, Math.min(5000, Math.round(Date.now() - page.recDownTime))), delay: 0 })
        page.recPrevUp = Date.now(); page.recDownCombo = ""; page.recCount += 1
    }

    // editable ms field
    component NumField: Rectangle {
        property int value: 0
        signal committed(int v)
        width: 64; height: 24; radius: Theme.radiusSm
        color: Theme.bg; border.width: 1
        border.color: numIn.activeFocus ? Theme.accent : Theme.cardBorder
        TextInput {
            id: numIn
            anchors.fill: parent; anchors.leftMargin: 8; anchors.rightMargin: 8
            verticalAlignment: TextInput.AlignVCenter
            text: parent.value; color: Theme.text
            font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
            selectByMouse: true; validator: IntValidator { bottom: 0; top: 65535 }
            onEditingFinished: parent.committed(parseInt(text) || 0)
        }
    }

    // ---------------------------------------------- not connected / no access
    MouseConnectState {}

    // ---------------------------------------------- connected: the editor
    FitScroll {
        id: scroller
        visible: mouse.present && !mouse.needsProfileSetup
        anchors.top: parent.top; anchors.left: parent.left; anchors.right: parent.right
        anchors.bottom: pbar.visible ? pbar.top : parent.bottom
        anchors.margins: 20; anchors.bottomMargin: 16
        content: fitBox

        Column {
            id: fitBox
            width: scroller.availableWidth

            RowLayout {
                width: parent.width
                spacing: 16

                // -------- LEFT: sequence + Add event / Record --------
                Card {
                    title: qsTranslate("UI", "Sequence")
                    headerValue: page.steps.length + " step" + (page.steps.length === 1 ? "" : "s")
                    Layout.preferredWidth: 360; Layout.minimumWidth: 300; Layout.alignment: Qt.AlignTop
                    // pinned above the list so they stay put as steps are added
                    Row {
                        width: parent.width; spacing: 6; bottomPadding: 2
                        PillButton { label: qsTranslate("UI", "+ Add event"); onClicked: page.addEvent() }
                        PillButton { label: qsTranslate("UI", "⏺ Record"); highlight: page.recording; onClicked: page.startRecord() }
                        PillButton {
                            label: qsTranslate("UI", "Speed ") + page.speedLabel(page.speed)
                            highlight: page.speed !== 1.0
                            onClicked: page.cycleSpeed()
                        }
                    }
                    Text {
                        visible: page.steps.length === 0
                        width: parent.width; wrapMode: Text.WordWrap
                        text: page.unreadable
                              ? qsTranslate("UI", "This button's saved macro was made in another app, so it can't be shown here. Building a new one replaces it.")
                              : qsTranslate("UI", "Empty — + Add event, then pick what it does on the right (or ⏺ Record).")
                        color: Theme.textDim; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                    }
                    ListView {
                        id: stepList
                        width: parent.width
                        height: page.steps.length ? Math.min(9, page.steps.length) * 40 : 0
                        clip: true; spacing: 6; boundsBehavior: Flickable.StopAtBounds
                        model: page.steps.length
                        FastWheel { flick: stepList }
                        delegate: Rectangle {
                            required property int index
                            width: ListView.view.width; height: 34; radius: Theme.radius
                            color: page.sel === index ? Theme.cardHover : "transparent"
                            border.color: page.sel === index ? Theme.accent : Theme.cardBorder; border.width: 1
                            Row {
                                anchors.fill: parent; anchors.leftMargin: 10; anchors.rightMargin: 66; spacing: 8
                                Text {
                                    anchors.verticalCenter: parent.verticalCenter; width: 16
                                    text: (index + 1); color: Theme.textDim
                                    font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                                }
                                Text {
                                    anchors.verticalCenter: parent.verticalCenter; width: 110; elide: Text.ElideRight
                                    text: page.stepLabel(page.steps[index]); color: Theme.text; font.bold: true
                                    font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                                }
                                Text {
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: page.stepTiming(page.steps[index]); color: Theme.textDim
                                    font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                                }
                            }
                            Row {
                                anchors.right: parent.right; anchors.rightMargin: 8
                                anchors.verticalCenter: parent.verticalCenter; spacing: 4
                                component Mini: Rectangle {
                                    property string glyph: ""; signal act()
                                    width: 22; height: 22; radius: 5
                                    color: mh.hovered ? Theme.cardHover : "transparent"
                                    border.color: Theme.cardBorder; border.width: 1
                                    Text { anchors.centerIn: parent; text: parent.glyph; color: Theme.textDim; font.pixelSize: Theme.fontS }
                                    HoverHandler { id: mh }
                                    TapHandler { onTapped: parent.act() }
                                }
                                Mini { glyph: "⧉"; onAct: { page.sel = index; page.duplicate() } }
                                Mini { glyph: "✕"; onAct: page.removeStep(index) }
                            }
                            TapHandler { onTapped: page.sel = index }
                        }
                    }
                }

                // -------- RIGHT: button picker + always-on step editor --------
                ColumnLayout {
                    Layout.fillWidth: true; Layout.alignment: Qt.AlignTop
                    spacing: 12

                    // dense grouped button picker
                    Card {
                        title: qsTranslate("UI", "Button")
                        Layout.fillWidth: true
                        spacing: 5
                        headerValue: (mouse.macroSlotsFree >= 0 ? mouse.macroSlotsFree + qsTranslate("UI", " slots free") : "")
                                     + (page.committedMacro ? qsTranslate("UI", "  ·  runs a macro") : "")
                        Repeater {
                            model: mouse.buttonGroups
                            delegate: RowLayout {
                                required property var modelData
                                width: parent.width; spacing: 8
                                Text {
                                    text: modelData.group; color: Theme.textFaint
                                    Layout.preferredWidth: 52; Layout.alignment: Qt.AlignTop | Qt.AlignLeft
                                    topPadding: 6
                                    font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                                }
                                Flow {
                                    Layout.fillWidth: true; spacing: 6
                                    Repeater {
                                        model: modelData.buttons
                                        delegate: PillButton {
                                            required property var modelData
                                            label: modelData.name
                                            highlight: page.btn === modelData.index
                                            onClicked: page.btn = modelData.index
                                        }
                                    }
                                }
                            }
                        }
                        // blank the orphans: sectors left behind by macro edits/clears
                        // that nothing references any more (incl. old G HUB leftovers).
                        // Applying a macro sweeps these automatically — this is the
                        // manual sweep, so keep it visible instead of surfacing it only
                        // once slots run low (where nobody can find it).
                        Row {
                            width: parent.width; spacing: 8; topPadding: 4
                            visible: mouse.macroSlotsFree >= 0
                            PillButton {
                                label: qsTranslate("UI", "♻ Free unused slots")
                                enabled: !mouse.busy
                                onClicked: mouse.reclaimSlots()
                            }
                            Text {
                                anchors.verticalCenter: parent.verticalCenter
                                width: parent.width - 160
                                wrapMode: Text.WordWrap
                                text: qsTranslate("UI", "Blanks stored macros nothing points at (edits leave orphans behind).")
                                color: Theme.textFaint
                                font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                            }
                        }
                    }

                    // how the macro plays. Toggle needs a second button set to Stop
                    // macros: the mouse can't stop a repeating macro from the button
                    // that started it (measured on a G502 X).
                    Card {
                        title: qsTranslate("UI", "Playback")
                        Layout.fillWidth: true
                        spacing: 6
                        Flow {
                            width: parent.width; spacing: 6
                            Repeater {
                                model: [["once", qsTranslate("UI", "Once")],
                                        ["hold", qsTranslate("UI", "While held")],
                                        ["toggle", qsTranslate("UI", "Until stopped")],
                                        ["pctoggle", qsTranslate("UI", "Toggle")]]
                                delegate: PillButton {
                                    required property var modelData
                                    label: modelData[1]
                                    highlight: page.mode === modelData[0]
                                    onClicked: { page.mode = modelData[0]; page.touch() }
                                }
                            }
                        }
                        Text {
                            width: parent.width; wrapMode: Text.WordWrap
                            visible: page.mode === "pctoggle"
                            text: qsTranslate("UI", "One press starts it, the next press stops it. Deadband plays this one, so it only works while Deadband is running (it can stay in the tray, see Settings → General → Startup and tray); otherwise the button does nothing. Some games' anti-cheat dislikes input generated by software.")
                            color: Theme.textFaint
                            font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                        }
                        Text {
                            width: parent.width; wrapMode: Text.WordWrap
                            visible: page.mode === "pctoggle" && page.toggleProblem.length > 0
                            text: page.toggleProblem === "toggle-no-uinput"
                                  ? qsTranslate("UI", "⚠ Deadband can't create its virtual keyboard on this computer. Install Deadband's mouse udev rule again (Manual → The mouse), then log out and back in.")
                                  : page.toggleProblem === "toggle-no-read"
                                  ? qsTranslate("UI", "⚠ Deadband can't read the mouse's button presses. Install Deadband's mouse udev rule again (Manual → The mouse), then replug the mouse.")
                                  : qsTranslate("UI", "⚠ Toggle is available on Linux only.")
                            color: Theme.warn
                            font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                        }
                        Text {
                            width: parent.width; wrapMode: Text.WordWrap
                            visible: page.mode === "once" || page.mode === "hold"
                            text: page.mode === "hold"
                                  ? qsTranslate("UI", "Repeats for as long as you hold the button.")
                                  : qsTranslate("UI", "Plays once per press.")
                            color: Theme.textFaint
                            font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                        }
                        Text {
                            width: parent.width; wrapMode: Text.WordWrap
                            visible: page.mode === "toggle"
                            text: qsTranslate("UI", "Repeats after one press until you press a button set to Stop macros. Pick that button here. Turning the mouse off also stops it.")
                            color: Theme.textFaint
                            font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                        }
                        RowLayout {
                            visible: page.mode === "toggle"
                            width: parent.width; spacing: 8
                            Text {
                                text: qsTranslate("UI", "Stop with"); color: Theme.textFaint
                                Layout.preferredWidth: 52; Layout.alignment: Qt.AlignTop | Qt.AlignLeft
                                topPadding: 6
                                font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                            }
                            Flow {
                                Layout.fillWidth: true; spacing: 6
                                Repeater {
                                    model: mouse.buttonList
                                    delegate: PillButton {
                                        required property var modelData
                                        // never the left button: that would leave no way to click
                                        visible: modelData.index !== page.btn && modelData.index !== 0
                                        label: modelData.name
                                        highlight: { var _deps = [mouse.pending, mouse.bindings]
                                                     return page.isStopButton(modelData.index) }
                                        onClicked: mouse.stage("default", modelData.index, "stop-macros")
                                    }
                                }
                            }
                        }
                        Text {
                            width: parent.width; wrapMode: Text.WordWrap
                            visible: page.mode === "toggle" && !page.hasStopButton
                            text: qsTranslate("UI", "⚠ No button is set to Stop macros yet, so only turning the mouse off would stop this macro.")
                            color: Theme.warn
                            font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                        }
                    }

                    // selected-step editor — ALWAYS visible, greyed until a step is selected
                    Card {
                        title: page.hasSel ? qsTranslate("UI", "Step ") + (page.sel + 1) : qsTranslate("UI", "Step")
                        Layout.fillWidth: true
                        Column {
                            width: parent.width
                            enabled: page.hasSel
                            opacity: page.hasSel ? 1 : 0.4
                            spacing: Math.max(6, Math.round(10 * Theme.vComp))

                            Text { text: page.hasSel ? qsTranslate("UI", "Action") : qsTranslate("UI", "Select a step to edit it"); color: Theme.textDim
                                   font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                            Flow {
                                width: parent.width; spacing: 6
                                Repeater {
                                    model: [["key", qsTranslate("UI", "Key")], ["click", qsTranslate("UI", "Mouse click")], ["scroll", qsTranslate("UI", "Scroll")], ["media", qsTranslate("UI", "Media")], ["text", qsTranslate("UI", "Text")]]
                                    delegate: PillButton {
                                        required property var modelData
                                        label: modelData[1]
                                        highlight: page.curType === modelData[0]
                                        onClicked: page.setType(page.sel, modelData[0])
                                    }
                                }
                            }

                            // ---- target, per type ----
                            Row {   // Key -> opens the keyboard popout (keeps the panel clean)
                                width: parent.width; spacing: 10; visible: page.curType === "key"
                                Text { text: qsTranslate("UI", "Key"); color: Theme.textDim; width: 92
                                       anchors.verticalCenter: parent.verticalCenter
                                       font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                                PillButton {
                                    label: (page.curCombo() || "—") + qsTranslate("UI", "    ⌨ Change")
                                    onClicked: kbPop.open()
                                }
                            }
                            Flow {  // Click
                                width: parent.width; spacing: 6; visible: page.curType === "click"
                                Repeater {
                                    model: [[1, qsTranslate("UI", "Left Click")], [2, qsTranslate("UI", "Right Click")], [3, qsTranslate("UI", "Middle Click")], [4, qsTranslate("UI", "Back")], [5, qsTranslate("UI", "Forward")]]
                                    delegate: PillButton {
                                        required property var modelData
                                        label: modelData[1]
                                        highlight: page.curType === "click" && page.steps[page.sel].button === modelData[0]
                                        onClicked: page.setField(page.sel, "button", modelData[0])
                                    }
                                }
                            }
                            Flow {  // Scroll
                                width: parent.width; spacing: 6; visible: page.curType === "scroll"
                                Repeater {
                                    model: [[1, qsTranslate("UI", "Scroll Up")], [-1, qsTranslate("UI", "Scroll Down")]]
                                    delegate: PillButton {
                                        required property var modelData
                                        label: modelData[1]
                                        highlight: page.curType === "scroll" && (page.steps[page.sel].delta >= 0) === (modelData[0] > 0)
                                        onClicked: page.setField(page.sel, "delta", modelData[0])
                                    }
                                }
                            }
                            Flow {  // Media
                                width: parent.width; spacing: 6; visible: page.curType === "media"
                                Repeater {
                                    model: mouse.mediaActions
                                    delegate: PillButton {
                                        required property var modelData
                                        label: modelData.name
                                        highlight: page.curType === "media" && page.steps[page.sel].code === modelData.code
                                        onClicked: page.setMedia(page.sel, modelData.code, modelData.name)
                                    }
                                }
                            }
                            QQC.TextField {  // Text
                                visible: page.curType === "text"
                                width: parent.width
                                text: page.curType === "text" ? page.steps[page.sel].text : ""
                                placeholderText: qsTranslate("UI", "text to type…")
                                color: Theme.text; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                                background: Rectangle { color: Theme.bg; radius: 6; border.color: Theme.cardBorder; border.width: 1 }
                                onEditingFinished: page.setField(page.sel, "text", text)
                            }

                            // ---- timing ----
                            Row {
                                width: parent.width; spacing: 10; topPadding: 4
                                visible: page.selTimed
                                Text { text: qsTranslate("UI", "During (hold)"); color: Theme.textDim; width: 92
                                       anchors.verticalCenter: parent.verticalCenter
                                       font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                                AccentSlider {
                                    width: parent.width - 92 - 74; from: 0; to: 2000
                                    anchors.verticalCenter: parent.verticalCenter
                                    value: page.selTimed ? (page.steps[page.sel].hold || 0) : 0
                                    onMoved: function (v) { page.setField(page.sel, "hold", Math.round(v)) }
                                }
                                NumField {
                                    anchors.verticalCenter: parent.verticalCenter
                                    value: page.selTimed ? (page.steps[page.sel].hold || 0) : 0
                                    onCommitted: function (v) { page.setField(page.sel, "hold", v) }
                                }
                            }
                            Row {
                                width: parent.width; spacing: 10
                                Text { text: qsTranslate("UI", "Between (delay)"); color: Theme.textDim; width: 92
                                       anchors.verticalCenter: parent.verticalCenter
                                       font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                                AccentSlider {
                                    width: parent.width - 92 - 74; from: 0; to: 2000
                                    anchors.verticalCenter: parent.verticalCenter
                                    value: page.hasSel ? (page.steps[page.sel].delay || 0) : 0
                                    onMoved: function (v) { page.setField(page.sel, "delay", Math.round(v)) }
                                }
                                NumField {
                                    anchors.verticalCenter: parent.verticalCenter
                                    value: page.hasSel ? (page.steps[page.sel].delay || 0) : 0
                                    onCommitted: function (v) { page.setField(page.sel, "delay", v) }
                                }
                            }
                            // ---- step tools ----
                            Flow {
                                width: parent.width; spacing: 6; topPadding: 4
                                PillButton { label: qsTranslate("UI", "Duplicate"); onClicked: page.duplicate() }
                                PillButton { label: qsTranslate("UI", "Copy"); onClicked: page.copyStep() }
                                PillButton { label: qsTranslate("UI", "Paste"); enabled: page.clip !== null; onClicked: page.pasteStep() }
                                PillButton { label: qsTranslate("UI", "Move ▲"); enabled: page.sel > 0; onClicked: page.move(-1) }
                                PillButton { label: qsTranslate("UI", "Move ▼"); enabled: page.sel >= 0 && page.sel < page.steps.length - 1; onClicked: page.move(1) }
                                PillButton { label: qsTranslate("UI", "Remove"); onClicked: page.removeStep(page.sel) }
                            }
                        }
                    }
                }
            }
        }
    }

    // ---- keyboard popout (Key target) ----
    QQC.Popup {
        id: kbPop
        objectName: "kbPop"
        anchors.centerIn: QQC.Overlay.overlay
        modal: true; dim: true; padding: 16
        background: Rectangle { color: Theme.card; border.color: Theme.cardBorder; border.width: 1; radius: Theme.radius }
        contentItem: Column {
            spacing: 10
            Text { text: qsTranslate("UI", "Choose a key"); color: Theme.text; font.family: Theme.fontFamily
                   font.pixelSize: Theme.fontL; font.weight: Font.DemiBold }
            KeyGrid { onPicked: function (combo) { page.setField(page.sel, "combo", combo); kbPop.close() } }
        }
    }

    // ---- keystroke recording overlay ----
    Item {
        id: capture
        anchors.fill: parent
        z: 2000
        visible: page.recording
        focus: page.recording
        Keys.onPressed: function (event) { page.recPress(event); event.accepted = true }
        Keys.onReleased: function (event) { page.recRelease(event); event.accepted = true }
        Rectangle {
            anchors.fill: parent; color: "#D0000000"
            Column {
                anchors.centerIn: parent; spacing: 14
                Row {
                    anchors.horizontalCenter: parent.horizontalCenter; spacing: 10
                    Rectangle { width: 12; height: 12; radius: 6; color: Theme.warn
                                anchors.verticalCenter: parent.verticalCenter
                                SequentialAnimation on opacity { loops: Animation.Infinite
                                    NumberAnimation { to: 0.3; duration: 500 } NumberAnimation { to: 1; duration: 500 } } }
                    Text { text: qsTranslate("UI", "Recording keystrokes"); color: Theme.text
                           font.family: Theme.fontFamily; font.pixelSize: Theme.fontL; font.weight: Font.DemiBold }
                }
                Text {
                    anchors.horizontalCenter: parent.horizontalCenter
                    text: page.recCount + qsTranslate("UI", " captured  ·  timing is measured live")
                    color: Theme.textDim; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                }
                Text {
                    anchors.horizontalCenter: parent.horizontalCenter
                    text: qsTranslate("UI", "Press keys to add them. Modifiers chord onto the next key.")
                    color: Theme.textFaint; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                }
                PillButton { anchors.horizontalCenter: parent.horizontalCenter
                             label: qsTranslate("UI", "■ Stop (Esc)"); highlight: true; onClicked: page.stopRecord() }
            }
        }
    }

    // shared queue bar (buttons + sensor + macros); one Apply writes everything
    MousePendingBar {
        id: pbar
        anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
        anchors.leftMargin: 20; anchors.rightMargin: 20; anchors.bottomMargin: 20
    }
}
