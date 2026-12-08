import QtQuick
import Theme
import components

// Full-window onboarding tour layer hosted by ShellView (above sidebar, top bar and page).
// Reads the `guide` context property (GuideController).
//
// Layout: the dim with a cut-out and a pulsing ring around the target; a plain text block
// (no card) centred on the page, moved clear of the target when the two would collide; a
// dashed arrow from the target to the text block; and a fixed footer (step navigation and
// two checkboxes) that stays in the same place on every step.
Item {
    id: root

    signal closeFinished()

    // The tour dim is dark, so these are on-dark colours (the Theme tokens are light-theme).
    readonly property color stageColor: "#C9D1DB"
    readonly property color titleColor: "#E7EBF1"
    readonly property color bodyColor: "#BAC2CE"
    readonly property color hintColor: "#AEB6C2"

    readonly property real _topMargin: 48
    readonly property real _footerBottom: 28
    readonly property real _clearance: 24
    readonly property real _textMaxWidth: 520
    readonly property real _textSideMargin: 48

    // "Skip all tips" confirmation card is open.
    property bool confirmOpen: false

    focus: true
    // Claim the tour keys before the page's own Shortcuts (frame stepping on Left/Right)
    // see them: an accepted ShortcutOverride keeps the key out of the shortcut map.
    Keys.onShortcutOverride: (event) => {
        if (event.modifiers === Qt.NoModifier
                && (event.key === Qt.Key_Left || event.key === Qt.Key_Right || event.key === Qt.Key_Escape))
            event.accepted = true
    }
    Keys.onEscapePressed: {
        if (root.confirmOpen) root.cancelSkipAll()
        else guide.finish(dontShowBox.checked)
    }
    Keys.onLeftPressed: { if (!root.confirmOpen) guide.previous() }
    Keys.onRightPressed: { if (!root.confirmOpen) guide.next() }

    Connections {
        target: guide
        function onActiveChanged() {
            if (guide.active) {
                // Both choices start unticked on every tour.
                dontShowBox.checked = false
                skipAllBox.checked = false
                root.confirmOpen = false
                root.forceActiveFocus()
            } else {
                hideTimer.restart()
            }
        }
    }

    // Lets the fade-out finish before the host hides the widget.
    Timer {
        id: hideTimer
        interval: Theme.motion.page + 20
        onTriggered: if (!guide.active) root.closeFinished()
    }

    function cancelSkipAll() {
        skipAllBox.checked = false
        root.confirmOpen = false
        root.forceActiveFocus()
    }

    // A still picture of the batch download dialog (Settings > Model checkpoints), drawn with demo
    // values at 1:1 within 520 x 400 and scaled down only when the window is narrower. It takes no
    // clicks and never takes focus.
    Component {
        id: consentIllustration
        Item {
            readonly property real _scale: Math.min(1, width / 520)
            height: Math.round(400 * _scale)
            Item {
                width: 520
                height: 400
                scale: parent._scale
                transformOrigin: Item.TopLeft

                Column {
                    width: 520
                    spacing: 14

                    Grid {
                        width: 520
                        columns: 3
                        spacing: 10
                        DownloadFlipCard {
                            width: (520 - 20) / 3
                            interactive: false
                            name: "SAM 2.1 Hiera Tiny"
                            usage: qsTr("AOI segmentation")
                            badgeText: "Apache-2.0"
                            sizeText: "148.8 MB"
                            checked: true
                        }
                        DownloadFlipCard {
                            width: (520 - 20) / 3
                            interactive: false
                            name: "DINOv2 ViT-B/14"
                            usage: qsTr("AOI feature extraction")
                            badgeText: "Apache-2.0"
                            sizeText: "330.3 MB"
                            checked: true
                        }
                        DownloadFlipCard {
                            width: (520 - 20) / 3
                            interactive: false
                            name: "CoTracker3"
                            usage: qsTr("Video point tracking")
                            restricted: true
                            badgeText: qsTr("Non-commercial")
                            sizeText: "97.2 MB"
                        }
                    }

                    DownloadTermCard {
                        width: 520
                        interactive: false
                        name: "CoTracker3"
                        license: "CC BY-NC 4.0"
                        sizeText: "97.2 MB"
                        restrictions: [qsTr("Non-commercial")]
                        restricted: true
                    }
                    DownloadTermCard {
                        width: 520
                        interactive: false
                        name: "DINOv2 ViT-B/14"
                        license: "Apache-2.0"
                        sizeText: "330.3 MB"
                    }
                }
            }
            MouseArea { anchors.fill: parent; acceptedButtons: Qt.AllButtons }
        }
    }

    // Target rect (already padded for the ring); empty when there is no target.
    readonly property rect _target: guide.targetRect
    readonly property real _tx: _target.x
    readonly property real _ty: _target.y
    readonly property real _tw: _target.width
    readonly property real _th: _target.height
    readonly property real _tr: _tx + _tw
    readonly property real _tb: _ty + _th
    readonly property real _tcx: _tx + _tw / 2
    readonly property real _tcy: _ty + _th / 2

    // Text block geometry (textBlock and footer are declared below).
    readonly property real _bx: textBlock.x
    readonly property real _by: textBlock.y
    readonly property real _bw: textBlock.width
    readonly property real _bh: textBlock.height
    readonly property real _footerTop: footer.y

    function _clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)) }

    // Default: centred horizontally, and vertically in the band between the top margin and the footer.
    readonly property real _defaultY: _topMargin + (_footerTop - _topMargin - _bh) / 2
    // Does the target (grown by _clearance) overlap the text block at its default position?
    readonly property bool _collides: guide.hasTarget
        && _bx < _tr + _clearance && _bx + _bw > _tx - _clearance
        && _defaultY < _tb + _clearance && _defaultY + _bh > _ty - _clearance
    readonly property real _roomAbove: (_ty - _clearance) - _topMargin
    readonly property real _roomBelow: _footerTop - (_tb + _clearance)
    // Move to the roomier side (above or below the target) when the text fits there;
    // otherwise keep the default centre.
    readonly property real _textY: {
        if (!_collides) return _defaultY
        if (_roomAbove >= _roomBelow)
            return _roomAbove >= _bh ? _topMargin + (_roomAbove - _bh) / 2 : _defaultY
        return _roomBelow >= _bh ? _tb + _clearance + (_roomBelow - _bh) / 2 : _defaultY
    }

    // Side of the text block that faces the target: "above" / "below" / "left" / "right".
    // "" means no arrow: there is no target, or the two overlap because the page has no room.
    readonly property string _side: {
        if (!guide.hasTarget) return ""
        if (_tb <= _by) return "above"
        if (_ty >= _by + _bh) return "below"
        if (_tr <= _bx) return "left"
        if (_tx >= _bx + _bw) return "right"
        return ""
    }
    // Arrow ends: on the target's edge (aligned to the text when possible), and on the
    // text block's edge (x or y clamped inside the text, 8 px gap).
    readonly property real _xAlong: _clamp(_clamp(_tcx, _bx, _bx + _bw), _tx + 10, _tr - 10)
    readonly property real _xText: _clamp(_xAlong, _bx, _bx + _bw)
    readonly property real _yAlong: _clamp(_clamp(_tcy, _by, _by + _bh), _ty + 10, _tb - 10)
    readonly property real _yText: _clamp(_yAlong, _by, _by + _bh)
    readonly property point _arrowFrom: {
        if (_side === "above") return Qt.point(_xAlong, _tb + 6)
        if (_side === "below") return Qt.point(_xAlong, _ty - 6)
        if (_side === "left") return Qt.point(_tr + 6, _yAlong)
        return Qt.point(_tx - 6, _yAlong)
    }
    readonly property point _arrowTo: {
        if (_side === "above") return Qt.point(_xText, _by - 8)
        if (_side === "below") return Qt.point(_xText, _by + _bh + 8)
        if (_side === "left") return Qt.point(_bx - 8, _yText)
        return Qt.point(_bx + _bw + 8, _yText)
    }

    // Whole tour layer: fades in and out with the tour, and takes no clicks while hidden.
    Item {
        id: layer
        anchors.fill: parent
        opacity: guide.active ? 1 : 0
        visible: opacity > 0
        Behavior on opacity {
            NumberAnimation { duration: Theme.fade(Theme.motion.page); easing.type: Easing.OutCubic }
        }

        // Blocks the page underneath while the tour is up.
        MouseArea {
            anchors.fill: parent
            acceptedButtons: Qt.AllButtons
            hoverEnabled: true
            onWheel: (wheel) => { wheel.accepted = true }
        }

        // Dim with a cut-out over the target; `closed` fades the cut-out shut while a step moves.
        SpotlightMask {
            anchors.fill: parent
            holeRect: root._target
            hasHole: guide.hasTarget
            holeRadius: Theme.rLg
            closed: guide.transitioning
        }

        // Ring, pulse, arrow and text: they fade out while a step moves.
        Item {
            id: decor
            anchors.fill: parent
            opacity: guide.transitioning ? 0 : (root.confirmOpen ? 0.25 : 1)
            Behavior on opacity {
                NumberAnimation {
                    duration: guide.transitioning ? Theme.fade(Theme.motion.fast) : Theme.fade(Theme.motion.base)
                    easing.type: Easing.OutCubic
                }
            }

            // Highlight ring + a soft pulse growing out of it.
            Rectangle {
                visible: guide.hasTarget
                x: root._tx
                y: root._ty
                width: root._tw
                height: root._th
                radius: Theme.rLg
                color: "transparent"
                border.width: 2
                border.color: "#E7EBF1"
            }
            Rectangle {
                id: pulse
                visible: guide.hasTarget && !Theme.reduceMotion
                property real grow: 0
                x: root._tx - grow
                y: root._ty - grow
                width: root._tw + 2 * grow
                height: root._th + 2 * grow
                radius: Theme.rLg + grow
                color: "transparent"
                border.width: 2
                border.color: "#E7EBF1"
                opacity: 0.55 * (1 - grow / 10)
                SequentialAnimation on grow {
                    running: pulse.visible && layer.visible
                    loops: Animation.Infinite
                    NumberAnimation { from: 0; to: 10; duration: Theme.motion.loopPulse; easing.type: Easing.OutCubic }
                    PauseAnimation { duration: 200 }
                }
            }

            SpringArrow {
                anchors.fill: parent
                minLength: 12  // tight gaps (text just under a large target) still get an arrow
                visible: root._side !== ""
                // Starts at the text and ends with the head on the target.
                from: root._arrowTo
                to: root._arrowFrom
                color: "#FFFFFF"
            }

            // Plain text block: no card, no border, left-aligned.
            Column {
                id: textBlock
                x: (root.width - width) / 2
                y: root._textY
                width: Math.min(root._textMaxWidth, root.width - 2 * root._textSideMargin)
                spacing: Theme.sp2
                transform: Translate {
                    y: guide.transitioning ? 6 : 0
                    Behavior on y { NumberAnimation { duration: Theme.dur(Theme.motion.base); easing.type: Easing.OutCubic } }
                }

                Text {
                    visible: guide.stageLabel !== ""
                    width: parent.width
                    horizontalAlignment: Text.AlignLeft
                    wrapMode: Text.WordWrap
                    text: guide.stageLabel
                    color: root.stageColor
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                    font.weight: Theme.weightSemibold
                }
                Text {
                    width: parent.width
                    horizontalAlignment: Text.AlignLeft
                    wrapMode: Text.WordWrap
                    text: guide.title
                    color: root.titleColor
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCardTitle
                    font.weight: Theme.weightSemibold
                    lineHeight: Theme.lhTight
                }
                Text {
                    width: parent.width
                    horizontalAlignment: Text.AlignLeft
                    wrapMode: Text.WordWrap
                    text: guide.body
                    color: root.bodyColor
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsBody
                    lineHeight: Theme.lhNormal
                }

                // Step picture (GuideStep.illustration), e.g. the download consent window.
                Loader {
                    width: parent.width
                    active: guide.illustration === "consent"
                    visible: active
                    sourceComponent: consentIllustration
                }
            }
        }

        // Fixed footer: same place on every step (fixed-width controls, no layout by content).
        Item {
            id: footer
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.bottom: parent.bottom
            anchors.bottomMargin: root._footerBottom
            width: 420
            height: navRow.height + Theme.sp3 + checkRow.height

            // [Previous]  n / N  [Next | Done]
            Row {
                id: navRow
                opacity: root.confirmOpen ? 0.35 : 1
                anchors.horizontalCenter: parent.horizontalCenter
                spacing: Theme.sp3

                Button {
                    width: 112
                    text: qsTr("Previous")
                    variant: "secondary"
                    size: "sm"
                    enabled: !guide.isFirst
                    onClicked: guide.previous()
                }
                Text {
                    width: 64
                    height: 30
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                    text: (guide.stepIndex + 1) + " / " + guide.stepCount
                    color: root.bodyColor
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                    font.weight: Theme.weightMedium
                    font.features: { "tnum": 1 }
                }
                Button {
                    width: 112
                    text: guide.isLast ? qsTr("Done") : qsTr("Next")
                    variant: "inverse"
                    size: "sm"
                    onClicked: {
                        if (guide.isLast) guide.finish(dontShowBox.checked)
                        else guide.next()
                    }
                }
            }

            // Two checkboxes side by side.
            Row {
                id: checkRow
                y: navRow.height + Theme.sp3
                anchors.horizontalCenter: parent.horizontalCenter
                spacing: Theme.sp4

                Checkbox {
                    id: dontShowBox
                    objectName: "dontShowCheckbox"
                    text: qsTr("Don't show again on this page")
                    textColor: root.hintColor
                    onDark: true
                }
                Checkbox {
                    id: skipAllBox
                    objectName: "skipAllTipsCheckbox"
                    text: qsTr("Skip all tips")
                    textColor: root.hintColor
                    onDark: true
                    onToggled: (on) => { if (on) root.confirmOpen = true }
                }
            }
        }

        // While the confirmation card is up, nothing underneath takes clicks.
        MouseArea {
            anchors.fill: parent
            enabled: root.confirmOpen
            acceptedButtons: Qt.AllButtons
            onWheel: (wheel) => { wheel.accepted = true }
        }

        // Confirm before every tour is switched off. A plain card, not Dialog.qml, which is
        // only used by the gallery.
        Rectangle {
            id: skipCard
            objectName: "skipAllConfirmCard"
            anchors.centerIn: parent
            width: 440
            height: skipContent.height + 48
            opacity: root.confirmOpen ? 1 : 0
            visible: opacity > 0
            Behavior on opacity {
                NumberAnimation { duration: Theme.fade(Theme.motion.fast); easing.type: Easing.OutCubic }
            }
            radius: Theme.rLg
            color: Theme.bgSurface
            border.width: 1
            border.color: Theme.borderDefault

            // Swallow clicks so they never reach the card's surroundings.
            MouseArea { anchors.fill: parent; acceptedButtons: Qt.AllButtons }

            Column {
                id: skipContent
                x: 24
                y: 24
                width: skipCard.width - 48
                spacing: Theme.sp3

                Text {
                    width: parent.width
                    horizontalAlignment: Text.AlignLeft
                    wrapMode: Text.WordWrap
                    text: qsTr("Skip all onboarding tours?")
                    color: Theme.textPrimary
                    font.family: Theme.fontDisplay
                    font.pixelSize: Theme.fsCardTitle
                    font.weight: Theme.weightSemibold
                    lineHeight: Theme.lhTight
                }
                Text {
                    width: parent.width
                    horizontalAlignment: Text.AlignLeft
                    wrapMode: Text.WordWrap
                    text: qsTr("Tours won't open on their own on any page from now on. You can turn them back on in Settings › Interface › Onboarding tour. Hints for locked actions still appear.")
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsBody
                    lineHeight: Theme.lhNormal
                }
                Item {
                    width: parent.width
                    height: 36

                    Row {
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: Theme.sp2

                        Button {
                            text: qsTr("Cancel")
                            variant: "secondary"
                            size: "md"
                            onClicked: root.cancelSkipAll()
                        }
                        Button {
                            text: qsTr("Confirm")
                            variant: "inverse"
                            size: "md"
                            onClicked: {
                                root.confirmOpen = false
                                guide.skipAll()
                            }
                        }
                    }
                }
            }
        }
    }
}
