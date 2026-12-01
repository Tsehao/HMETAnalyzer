import QtQuick
import Theme

// Main inspector action (D1). Idle -> running (fill grows, label "Running 42%")
// -> done (green, MorphCheckLoader contracts and ticks, back to idle after motion.doneReset)
// or error (red, shake). A click while running emits cancelRequested(); otherwise clicked().
// Opt-in props keep the original look by default: variant "secondary" (surface button for a
// secondary action), size "sm" | "md" | "lg" (default lg), and blocked (muted look with a lock;
// the click still fires so a guard hint can explain what to do first).
Item {
    id: root

    property string text: qsTr("Run detection")
    property string runState: "idle"          // idle | running | done | error
    property real progress: 0                 // 0..1, used while running
    property bool indeterminate: false        // running without a known progress: a moving segment
    property string runningText: qsTr("Running %1%")
    property string doneText: qsTr("Done")
    property string errorText: qsTr("Run failed")
    property bool holdDone: false             // true keeps the done look (gallery / screenshots)
    property string variant: "primary"        // primary | secondary
    property string size: "lg"                // sm (30 px) | md (36 px) | lg (44 px)
    property bool blocked: false

    property bool forceHover: false
    property bool forcePressed: false
    property bool forceFocus: false

    signal clicked()
    signal cancelRequested()

    // Done flips back to idle once the done-reset time has elapsed (state change, not motion).
    property bool _doneElapsed: false
    readonly property string _visual: (runState === "done" && _doneElapsed) ? "idle"
                                      : (runState === "running" || runState === "done" || runState === "error") ? runState
                                      : "idle"
    readonly property bool _hot: hover.hovered || forceHover
    readonly property bool _down: tap.pressed || forcePressed
    readonly property bool _muted: blocked && _visual === "idle"
    readonly property bool _secondary: variant === "secondary" && !blocked
    readonly property bool _bordered: _visual !== "done" && _visual !== "error" && (blocked || _secondary)
    readonly property color _borderColor: (_hot || _down) ? Theme.borderStrong : Theme.borderDefault
    readonly property color _fgColor: _muted ? Theme.textSecondary : (_secondary ? Theme.textPrimary : Theme.textOnPrimary)
    readonly property int _fontPx: size === "sm" ? Theme.fsControlSm : (size === "lg" ? Theme.fsBody : Theme.fsControl)

    readonly property color _bgColor: {
        if (_visual === "done") return Theme.success
        if (_visual === "error") return Theme.danger
        if (_muted) return (_hot || _down) ? Theme.borderDefault : Theme.bgSubtle
        if (_secondary) return _down ? Theme.bgSubtle : (_hot ? Theme.bgHover : Theme.bgSurface)
        if (_down) return Qt.darker(Theme.primaryHover, 1.08)
        if (_hot) return Theme.primaryHover
        return Theme.primary
    }

    implicitWidth: size === "sm" ? 128 : 240
    implicitHeight: size === "sm" ? 30 : (size === "lg" ? 44 : 36)
    activeFocusOnTab: true
    opacity: enabled ? 1 : 0.45

    readonly property bool _unknown: indeterminate && _visual === "running"
    property real _slide: 0                   // position of the moving segment, 0..1

    onRunStateChanged: _doneElapsed = false

    NumberAnimation on _slide {
        from: 0
        to: 1
        duration: Theme.motion.loopPulse
        loops: Animation.Infinite
        running: root._unknown && root.visible && !Theme.reduceMotion
    }

    Timer {
        id: resetTimer
        interval: Theme.motion.doneReset
        running: root.runState === "done" && !root._doneElapsed && !root.holdDone
        onTriggered: root._doneElapsed = true
    }

    Keys.onSpacePressed: root._activate()
    Keys.onReturnPressed: root._activate()
    Keys.onEnterPressed: root._activate()

    function _activate() {
        if (!root.enabled) return
        if (root._visual === "running") root.cancelRequested()
        else root.clicked()
    }

    HoverHandler {
        id: hover
        enabled: root.enabled
        cursorShape: Qt.PointingHandCursor
    }

    TapHandler {
        id: tap
        enabled: root.enabled
        onTapped: root._activate()
    }

    Item {
        id: body
        anchors.fill: parent
        transform: Translate { id: shakeT; x: 0 }

        Rectangle {
            id: bg
            anchors.fill: parent
            radius: Theme.rMd
            clip: true
            color: root._bgColor
            border.width: root._bordered ? 1 : 0
            border.color: root._borderColor
            Behavior on color { ColorAnimation { duration: Theme.motion.fast; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard } }
            Behavior on border.color { ColorAnimation { duration: Theme.motion.fast } }

            // Inner fill that grows with progress while running (D1). Inset by the border so it never covers it.
            Rectangle {
                id: fill
                readonly property int _inset: root._bordered ? 1 : 0
                readonly property real _track: parent.width - 2 * _inset
                // Reduce motion shows a still segment.
                x: _inset + (root._unknown && !Theme.reduceMotion ? root._slide * _track * 0.7 : 0)
                y: _inset
                height: parent.height - 2 * _inset
                width: root._visual !== "running" ? 0
                       : _track * (root._unknown ? 0.3 : Math.max(0, Math.min(1, root.progress)))
                color: root._secondary ? Theme.primarySubtle : Theme.textOnPrimary
                opacity: root._secondary ? 1 : 0.18
                Behavior on width { NumberAnimation { duration: Theme.motion.base; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard } }
            }

            // Red flash on error: a lighter danger tint that fades back to the stable danger colour.
            Rectangle {
                id: flash
                anchors.fill: parent
                color: Qt.lighter(Theme.danger, 1.5)
                opacity: 0
            }
        }

        // Labels crossfade through the QML states below.
        Row {
            id: idleLabel
            anchors.centerIn: parent
            spacing: Theme.sp2
            opacity: 1
            Icon {
                visible: root.blocked
                name: "lock"
                size: 16
                color: root._fgColor
            }
            Text {
                height: 16
                verticalAlignment: Text.AlignVCenter
                text: root.text
                color: root._fgColor
                font.family: Theme.fontFamily
                font.pixelSize: root._fontPx
                font.weight: Theme.weightSemibold
            }
        }
        Text {
            id: runLabel
            anchors.centerIn: parent
            // Some pages pass fixed text without a percentage.
            text: root.runningText.indexOf("%1") >= 0
                  ? root.runningText.arg(Math.round(Math.max(0, Math.min(1, root.progress)) * 100))
                  : root.runningText
            opacity: 0
            color: root._fgColor
            font.family: Theme.fontFamily
            font.pixelSize: root._fontPx
            font.weight: Theme.weightSemibold
            font.features: { "tnum": 1 }
        }
        Item {
            id: doneLabel
            anchors.centerIn: parent
            width: doneCheck.width + Theme.sp2 + doneText.implicitWidth
            height: 16
            opacity: 0
            MorphCheckLoader {
                id: doneCheck
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                width: 16
                height: 16
                ringColor: Theme.textOnPrimary
                doneColor: Theme.textOnPrimary
                checkColor: Theme.success
                // Only shown (and animated) while the done look is on screen.
                visible: root._visual === "done"
                done: root._visual === "done"
            }
            Text {
                id: doneText
                anchors.left: doneCheck.right
                anchors.leftMargin: Theme.sp2
                anchors.verticalCenter: parent.verticalCenter
                text: root.doneText
                color: Theme.textOnPrimary
                font.family: Theme.fontFamily
                font.pixelSize: root._fontPx
                font.weight: Font.DemiBold
            }
        }
        Item {
            id: errorLabel
            anchors.centerIn: parent
            width: errIcon.width + Theme.sp2 + errText.implicitWidth
            height: 16
            opacity: 0
            Icon {
                id: errIcon
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                name: "alert"
                size: 16
                color: Theme.textOnPrimary
            }
            Text {
                id: errText
                anchors.left: errIcon.right
                anchors.leftMargin: Theme.sp2
                anchors.verticalCenter: parent.verticalCenter
                text: root.errorText
                color: Theme.textOnPrimary
                font.family: Theme.fontFamily
                font.pixelSize: root._fontPx
                font.weight: Font.DemiBold
            }
        }
    }

    states: [
        State {
            name: "running"
            PropertyChanges { target: idleLabel; opacity: 0 }
            PropertyChanges { target: runLabel; opacity: 1 }
        },
        State {
            name: "done"
            PropertyChanges { target: idleLabel; opacity: 0 }
            PropertyChanges { target: doneLabel; opacity: 1 }
        },
        State {
            name: "error"
            PropertyChanges { target: idleLabel; opacity: 0 }
            PropertyChanges { target: errorLabel; opacity: 1 }
        }
    ]
    state: _visual === "idle" ? "" : _visual

    transitions: [
        // D1 error: 2 px horizontal shake (3 cycles inside motion.base, decorative: off under reduce motion)
        // and a red flash that fades back. The flash keeps its colour change under reduce motion.
        Transition {
            to: "error"
            ParallelAnimation {
                NumberAnimation { properties: "opacity"; duration: Theme.motion.base }
                SequentialAnimation {
                    NumberAnimation { target: shakeT; property: "x"; to: -2; duration: Theme.dur(Math.round(Theme.motion.base / 6)) }
                    NumberAnimation { target: shakeT; property: "x"; to: 2; duration: Theme.dur(Math.round(Theme.motion.base / 6)) }
                    NumberAnimation { target: shakeT; property: "x"; to: -2; duration: Theme.dur(Math.round(Theme.motion.base / 6)) }
                    NumberAnimation { target: shakeT; property: "x"; to: 2; duration: Theme.dur(Math.round(Theme.motion.base / 6)) }
                    NumberAnimation { target: shakeT; property: "x"; to: -2; duration: Theme.dur(Math.round(Theme.motion.base / 6)) }
                    NumberAnimation { target: shakeT; property: "x"; to: 0; duration: Theme.dur(Math.round(Theme.motion.base / 6)) }
                }
                NumberAnimation { target: flash; property: "opacity"; from: 0.9; to: 0; duration: Theme.motion.base }
            }
        },
        Transition {
            NumberAnimation { properties: "opacity"; duration: Theme.motion.base; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard }
        }
    ]

    FocusRing {
        target: root
        shown: root.activeFocus || root.forceFocus
        targetRadius: Theme.rMd
    }
}
