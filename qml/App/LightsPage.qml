import QtQuick
import QtQuick.Controls as QQC
import QtQuick.Layouts

// The Lights tab: per-zone color editing wired live to the controller render,
// effect presets, brightness/speed, a keyframe animation editor, and the global
// power settings. Every edit is STAGED like the other pages: the render and the
// page show it at once, the Save bar counts it, and nothing reaches the pad until
// Save. The lighting-profile pills and Play/Pause act immediately (they choose
// what's shown, they don't change a setting), as does the confirmed Restore.
Item {
    id: page

    property int sel: 0                       // selected zone, 0..nZones-1
    property var frames: [bridge.lightColors.slice()]
    // Per-model: the Cyclone exposes four lights, the Kaleid two.
    readonly property int nZones: bridge.lightNames.length
    // A different light count arrives (controllerChanged) BEFORE the new
    // controller's lighting is read: drop a pending stage built for the old
    // count and re-seed now, so nothing indexes past the new zones.
    onNZonesChanged: { stageTimer.stop(); syncFromBridge() }
    property int curFrame: 0
    property bool playing: true
    property string sleepSel: "10 min"

    // When the viewport is too short to stack all the control cards on the left,
    // the Power card moves into the slack under the controller (centre) so the
    // empty middle space is used before falling back to scrolling.
    readonly property bool compact: scroller.availableHeight > 0
                                    && scroller.availableHeight < 700

    Component.onCompleted: syncFromBridge()

    // Pull the page in line with the controller's real lighting state. Runs at
    // startup and whenever the bridge reads a new active slot back.
    function syncFromBridge() {
        frames = bridge.loadedFrames.length > 0 ? bridge.loadedFrames
                                                : [bridge.lightColors.slice()]
        curFrame = 0
        audioSw.checked = bridge.audioReactive
        wakeSw.checked = bridge.pickupWake
        sleepSel = bridge.sleepLabel
        briSlider.value = bridge.brightness
        spdSlider.value = bridge.speed
        selectZone(sel)
    }

    Connections {
        target: bridge
        function onLightingLoaded() { page.syncFromBridge() }
    }

    // ---- helpers -----------------------------------------------------------
    function _h2(x) { var s = Math.round(x * 255).toString(16); return s.length < 2 ? "0" + s : s }
    function colorToHex(c) { return "#" + _h2(c.r) + _h2(c.g) + _h2(c.b) }
    function hexToRgb(h) {
        h = ("" + h).replace("#", "")
        return [parseInt(h.substr(0, 2), 16), parseInt(h.substr(2, 2), 16), parseInt(h.substr(4, 2), 16)]
    }
    function randomVivid() { return colorToHex(Qt.hsva(Math.random(), 1, 1, 1)) }

    function selectZone(z) {
        sel = Math.max(0, Math.min(page.nZones - 1, z))
        picker.setColor(bridge.lightColors[sel])
    }
    function onZoneEdited(c) {
        var hex = colorToHex(c)
        bridge.setLight(sel, hex)
        frames[curFrame][sel] = hex
        stageTimer.restart()
    }
    // A colour drag fires many edits; stage the frames once it settles.
    Timer { id: stageTimer; interval: 60; onTriggered: page.stageAnimation() }
    function loadFrame(i) {
        for (var z = 0; z < page.nZones; z++) bridge.setLight(z, frames[i][z])
        picker.setColor(bridge.lightColors[sel])
    }
    function addFrame() {
        if (frames.length >= 8) return
        var f = frames.slice(); f.push(bridge.lightColors.slice())
        frames = f; curFrame = frames.length - 1; loadFrame(curFrame)
        stageAnimation()
    }
    function removeFrame() {
        if (frames.length <= 1) return
        var f = frames.slice(); f.splice(curFrame, 1); frames = f
        if (curFrame >= f.length) curFrame = f.length - 1
        loadFrame(curFrame)
        stageAnimation()
    }
    function randomizeFrame() {
        var f = frames.slice(); var fr = f[curFrame].slice()
        for (var z = 0; z < page.nZones; z++) fr[z] = randomVivid()
        f[curFrame] = fr; frames = f; loadFrame(curFrame)
        stageAnimation()
    }
    function stageAnimation() {
        var rgb = []
        for (var i = 0; i < frames.length; i++) {
            var fr = []
            for (var z = 0; z < page.nZones; z++) fr.push(hexToRgb(frames[i][z]))
            rgb.push(fr)
        }
        bridge.applyKeyframes(rgb)
    }
    function togglePlay() { playing = !playing; bridge.setPlayback(playing, curFrame + 1) }

    // ---- small reusable button --------------------------------------------
    component TextButton: Rectangle {
        property string label: ""
        property bool highlight: false
        signal clicked()
        implicitWidth: bt.implicitWidth + 22; implicitHeight: 30; radius: 7
        color: highlight ? Theme.accent : (hh.hovered ? Theme.cardHover : "#20232B")
        border.color: highlight ? Qt.lighter(Theme.accent, 1.2) : Theme.cardBorder
        border.width: 1
        Behavior on color { ColorAnimation { duration: 100 } }
        Text {
            id: bt; anchors.centerIn: parent; text: parent.label
            color: parent.highlight ? Theme.textOnAccent : Theme.text
            font.family: Theme.fontFamily; font.pixelSize: Theme.fontM
        }
        HoverHandler { id: hh }
        TapHandler { onTapped: parent.clicked() }
    }

    // Scroll fallback: fills a tall window, scrolls once the cards no longer fit.
    FitScroll {
        id: scroller
        anchors.fill: parent
        anchors.bottomMargin: pbar.height + 10   // reserve the Save bar's space (no reflow)
        content: lightRow
        topPadding: 20; bottomPadding: 20; leftPadding: 20; rightPadding: 20

    RowLayout {
        id: lightRow
        width: scroller.availableWidth
        height: Math.max(implicitHeight, scroller.availableHeight)
        spacing: 16

        // ============================ LEFT ============================
        ColumnLayout {
            id: leftCol
            Layout.fillWidth: true
            Layout.minimumWidth: 230; Layout.preferredWidth: 260; Layout.maximumWidth: 320
            Layout.fillHeight: true
            spacing: 16

            Card {
                title: qsTranslate("UI", "Lighting Profile"); Layout.fillWidth: true
                Text {
                    width: parent.width; wrapMode: Text.WordWrap
                    // Two separate sets of "profiles" are easy to mix up: say so.
                    text: bridge.lightingSlotSelectable
                          ? qsTranslate("UI", "Lighting has its own four profiles, separate from the controller profiles (P1–P4) at the top: switching one doesn't change the other. Picking one here switches the controller's lights straight away.")
                          : qsTranslate("UI", "Lighting has its own profiles, separate from the controller profiles at the top. Pick one on the controller with M + Y / B / A / X; whichever it shows is the one you're editing.")
                    color: Theme.textFaint; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                }
                Row {
                    width: parent.width; spacing: 8
                    Repeater {
                        model: 4
                        delegate: TextButton {
                            required property int index
                            label: "" + (index + 1)
                            implicitWidth: 44
                            highlight: bridge.ledSlot === index
                            // read-only indicator where the pad owns the selection
                            onClicked: if (bridge.lightingSlotSelectable) bridge.selectSlot(index)
                        }
                    }
                }
            }

            Card {
                title: qsTranslate("UI", "Presets"); Layout.fillWidth: true
                Flow {
                    width: parent.width; spacing: 8
                    Repeater {
                        model: bridge.presetNames
                        delegate: TextButton {
                            required property string modelData
                            label: qsTranslate("UI", modelData)
                            highlight: bridge.currentPreset === modelData
                            onClicked: bridge.applyPreset(modelData)
                        }
                    }
                    TextButton { label: qsTranslate("UI", "Off"); highlight: bridge.currentPreset === "Off"
                                 onClicked: bridge.lightsOff() }
                }
                Text {
                    width: parent.width; wrapMode: Text.WordWrap
                    visible: bridge.currentPreset === ""
                    text: qsTranslate("UI", "Showing custom colours. Pick a preset to replace them.")
                    color: Theme.textFaint; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                }
            }

            Card {
                title: qsTranslate("UI", "Brightness & Speed"); Layout.fillWidth: true
                Row {
                    width: parent.width
                    Text { text: qsTranslate("UI", "Brightness"); color: Theme.textDim
                           font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                    RowFill {}
                    Text { id: briLbl; text: bridge.brightness + "%"; color: Theme.text
                           font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                }
                AccentSlider {
                    id: briSlider
                    width: parent.width; from: 0; to: 100; value: bridge.brightness
                    onMoved: bridge.setBrightness(value)
                }
                Row {
                    width: parent.width
                    Text { text: qsTranslate("UI", "Speed"); color: Theme.textDim
                           font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                    RowFill {}
                    Text { id: spdLbl; text: bridge.speed + ""; color: Theme.text
                           font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                }
                AccentSlider {
                    id: spdSlider
                    width: parent.width; from: 1; to: 20; value: bridge.speed
                    onMoved: bridge.setSpeed(value)
                }
            }

            Card {
                title: qsTranslate("UI", "Power"); Layout.fillWidth: true
                visible: bridge.lightingPowerSupported
                // Lives on the left normally; reparents into the centre column's
                // slack (under the controller) when the viewport is short.
                parent: page.compact ? centerColumn : leftCol
                Row {
                    width: parent.width
                    Text { text: qsTranslate("UI", "Audio reactive"); color: Theme.text
                           font.family: Theme.fontFamily; font.pixelSize: Theme.fontM
                           anchors.verticalCenter: parent.verticalCenter }
                    RowFill {}
                    ToggleSwitch { id: audioSw; onToggled: bridge.setAudioReactive(audioSw.checked) }
                }
                Text {
                    width: parent.width; wrapMode: Text.WordWrap
                    text: qsTranslate("UI", "Experimental — arms the device flag, but live reactivity needs the host to stream audio (not yet implemented).")
                    color: Theme.textFaint
                    font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                }
                Row {
                    width: parent.width
                    Text { text: qsTranslate("UI", "Pick-up to wake"); color: Theme.text
                           font.family: Theme.fontFamily; font.pixelSize: Theme.fontM
                           anchors.verticalCenter: parent.verticalCenter }
                    RowFill {}
                    ToggleSwitch { id: wakeSw; onToggled: bridge.setPickupWake(wakeSw.checked) }
                }
                Text { text: qsTranslate("UI", "Sleep timer"); color: Theme.textDim
                       font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                Flow {
                    width: parent.width; spacing: 6
                    Repeater {
                        model: bridge.sleepOptions
                        delegate: TextButton {
                            required property string modelData
                            label: qsTranslate("UI", modelData)
                            highlight: page.sleepSel === modelData
                            onClicked: { page.sleepSel = modelData; bridge.setSleepTimeout(modelData) }
                        }
                    }
                }
            }

            Item { Layout.fillHeight: true }
        }

        // ============================ CENTER ============================
        ColumnLayout {
            id: centerColumn
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.horizontalStretchFactor: 2   // controller render gets the extra room
            spacing: 16
            Item {
                id: centerArea
                Layout.fillWidth: true
                // Yield the vertical slack to the Power card when it reparents here.
                Layout.fillHeight: !page.compact
                // Report the render + zone-picker height so it can't overflow and
                // overlap the side columns; centred when there's spare room.
                implicitHeight: centerCol.implicitHeight
                Column {
                    id: centerCol
                    width: parent.width
                    y: Math.max(0, (parent.height - implicitHeight) / 2)
                    spacing: 14
                ControllerView {
                    anchors.horizontalCenter: parent.horizontalCenter
                    // Cap the render when the viewport is short so the reparented
                    // Power card and side columns aren't pushed off the bottom.
                    width: Math.min(implicitWidth, centerArea.width - 24,
                                    page.compact ? 200 : 100000)
                    height: width / aspect
                }
                // Flow (not Row) so the zone chips wrap to a 2×2 block when the
                // center column is too narrow to hold them on one line, instead of
                // spilling over the neighbouring cards.
                Flow {
                    id: zoneChips
                    anchors.horizontalCenter: parent.horizontalCenter
                    // every chip as wide as the longest zone name (swatch + gap +
                    // padding), at least 96, so translated names stay inside
                    readonly property int chipW: {
                        let w = 0
                        for (let i = 0; i < page.nZones; ++i)
                            w = Math.max(w, chipFm.advanceWidth(qsTranslate("UI", bridge.lightNames[i] || "")))
                        return Math.max(96, Math.ceil(w) + 16 + 6 + 20)
                    }
                    FontMetrics { id: chipFm; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                    width: Math.min(page.nZones * chipW + (page.nZones - 1) * 6, centerArea.width)
                    spacing: 6
                    Repeater {
                        model: page.nZones
                        delegate: Rectangle {
                            required property int index
                            width: zoneChips.chipW; height: 40; radius: 8
                            color: "#1A1C22"
                            border.color: page.sel === index ? Theme.accent : Theme.cardBorder
                            border.width: page.sel === index ? 2 : 1
                            Row {
                                anchors.centerIn: parent; spacing: 6
                                Rectangle {
                                    width: 16; height: 16; radius: 4
                                    color: bridge.lightColors[index]
                                    border.color: "#555"; border.width: 1
                                    anchors.verticalCenter: parent.verticalCenter
                                }
                                Text {
                                    text: qsTranslate("UI", bridge.lightNames[index]); color: Theme.textDim
                                    font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                                    anchors.verticalCenter: parent.verticalCenter
                                }
                            }
                            TapHandler { onTapped: page.selectZone(index) }
                        }
                    }
                }
                // some units light Home and Profile the other way round (#48);
                // kept quiet, but here where someone with that unit will look
                Row {
                    anchors.horizontalCenter: parent.horizontalCenter
                    visible: bridge.canSwapHomeProfile
                    spacing: 10
                    Text {
                        text: qsTranslate("UI", "Home and Profile lights the wrong way round on your controller?")
                        width: Math.min(implicitWidth, centerArea.width - 110)
                        wrapMode: Text.WordWrap
                        color: Theme.textDim; font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontS
                        anchors.verticalCenter: parent.verticalCenter
                    }
                    ToggleSwitch {
                        checked: bridge.homeProfileSwapped
                        anchors.verticalCenter: parent.verticalCenter
                        onToggled: function (on) { bridge.setHomeProfileSwapped(on) }
                    }
                    Text {
                        text: qsTranslate("UI", "Swap")
                        color: Theme.textDim; font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontS
                        anchors.verticalCenter: parent.verticalCenter
                    }
                }
            }
            }
        }

        // ============================ RIGHT ============================
        ColumnLayout {
            Layout.fillWidth: true
            Layout.minimumWidth: 270; Layout.preferredWidth: 300; Layout.maximumWidth: 360
            Layout.fillHeight: true
            spacing: 16

            Card {
                title: qsTranslate("UI", "Zone — ") + qsTranslate("UI", bridge.lightNames[page.sel] || ""); Layout.fillWidth: true
                ColorPicker {
                    id: picker; width: parent.width
                    onEdited: page.onZoneEdited(c)
                }
            }

            Card {
                title: qsTranslate("UI", "Keyframes"); Layout.fillWidth: true
                Flow {
                    width: parent.width; spacing: 6
                    Repeater {
                        model: page.frames.length
                        delegate: TextButton {
                            required property int index
                            label: "" + (index + 1)
                            implicitWidth: 32
                            highlight: page.curFrame === index
                            onClicked: { page.curFrame = index; page.loadFrame(index) }
                        }
                    }
                    TextButton { label: "+"; implicitWidth: 32
                                 enabled: page.frames.length < 8
                                 opacity: page.frames.length < 8 ? 1 : 0.4
                                 onClicked: page.addFrame() }
                    TextButton { label: "−"; implicitWidth: 32
                                 enabled: page.frames.length > 1
                                 opacity: page.frames.length > 1 ? 1 : 0.4
                                 onClicked: page.removeFrame() }
                }
                Text {
                    width: parent.width
                    text: page.frames.length + qsTranslate("UI", " / 8 keyframes — edit zone colors per frame")
                    color: Theme.textFaint; font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontS; wrapMode: Text.WordWrap
                }
                Row {
                    width: parent.width; spacing: 8
                    TextButton { label: qsTranslate("UI", "Randomize"); onClicked: page.randomizeFrame() }
                    TextButton { label: page.playing ? qsTranslate("UI", "Pause") : qsTranslate("UI", "Play")
                                 visible: bridge.lightingPlaybackSupported
                                 onClicked: page.togglePlay() }
                }
            }

            // Rewrites the keyframe records from the factory baseline. Destructive,
            // so it confirms first.
            ConfirmButton {
                label: qsTranslate("UI", "Restore default lighting")
                confirmLabel: qsTranslate("UI", "Restore default lighting?")
                visible: bridge.lightingRestorable
                onConfirmed: bridge.restoreLighting()
            }

            Item { Layout.fillHeight: true }
        }
    }
    }

    PendingBar {
        id: pbar
        anchors.left: parent.left; anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.leftMargin: 20; anchors.rightMargin: 20; anchors.bottomMargin: 20
    }
}
