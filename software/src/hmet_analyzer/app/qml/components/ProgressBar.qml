import QtQuick
import Theme

// Linear progress (checklist 2.3). height defaults to 6 px; callers that set their own height keep it.
// - determinate (0 < value < 1): a soft highlight sweeps over the filled part. Value changes ease in both
//   directions (a decrease uses the shorter duration instead of jumping). value >= 1 settles the fill on
//   Theme.success; the danger tone keeps its colour.
// - indeterminate: two overlapping segments on different easing (the leading segment pulls out, the
//   trailing one contracts). Reduce motion shows a static 30 % tint instead.
// Every loop runs only while visible, not minimised, and with reduce motion off.
Item {
    id: root

    property real value: 0                  // 0..1
    property bool indeterminate: false
    property string tone: "primary"         // primary | success | danger

    readonly property color toneColor: tone === "success" ? Theme.success
                                       : tone === "danger" ? Theme.danger
                                       : Theme.primary
    readonly property real _v: Math.max(0, Math.min(1, value))
    readonly property color fillColor: (!indeterminate && _v >= 1 && tone !== "danger") ? Theme.success : toneColor
    readonly property bool _alive: visible && (Window.window ? Window.window.visibility !== Window.Minimized : true)
    readonly property bool _moving: _alive && !Theme.reduceMotion
    readonly property bool _sheenOn: _moving && !indeterminate && _v > 0 && _v < 1
    readonly property int _cycle: Theme.motion.loopPulse        // one indeterminate cycle
    readonly property int _lead: Math.round(_cycle * 0.6)       // leading segment travels in 60 % of it
    property real _last: 0

    // Animated geometry (fractions of the track width).
    property real _leadLeft: -0.35
    property real _leadRight: 0
    property real _tailLeft: -2
    property real _tailRight: 0
    property real _sweep: 0                 // determinate sheen progress, 0..1

    height: 6
    implicitWidth: 200
    implicitHeight: 6

    Rectangle {
        id: track
        anchors.fill: parent
        radius: height / 2
        color: root.indeterminate ? Qt.alpha(root.toneColor, 0.16) : Theme.bgSubtle
        clip: true

        // Determinate fill (D2). Progress values are essential feedback, so raw motion durations apply.
        Rectangle {
            id: fill
            visible: !root.indeterminate
            height: track.height
            width: 0
            radius: track.radius
            color: root.fillColor
            clip: true
            Behavior on color {
                ColorAnimation {
                    duration: Theme.motion.base
                    easing.type: Easing.Bezier
                    easing.bezierCurve: Theme.easing.standard
                }
            }

            // Running sheen: a soft highlight passes over the filled part while 0 < value < 1.
            Rectangle {
                id: sheen
                visible: root._sheenOn && fill.width > 0
                width: fill.width
                height: track.height
                x: -width + root._sweep * width * 2.2
                gradient: Gradient {
                    orientation: Gradient.Horizontal
                    GradientStop { position: 0.0; color: "transparent" }
                    GradientStop { position: 0.5; color: Qt.alpha(Theme.bgSurface, 0.38) }
                    GradientStop { position: 1.0; color: "transparent" }
                }
            }
        }

        // D2 value easing (increase: motion.base, decrease: motion.fast).
        NumberAnimation {
            id: grow
            target: fill
            property: "width"
            easing.type: Easing.Bezier
            easing.bezierCurve: Theme.easing.standard
        }

        // D3 indeterminate, two stages: a leading segment and a longer trailing tail.
        Rectangle {
            id: leadSegment
            visible: root.indeterminate && !Theme.reduceMotion
            x: root._leadLeft * track.width
            width: Math.max(0, (root._leadRight - root._leadLeft) * track.width)
            height: track.height
            radius: track.radius
            color: root.toneColor
        }
        Rectangle {
            id: tailSegment
            visible: root.indeterminate && !Theme.reduceMotion
            x: root._tailLeft * track.width
            width: Math.max(0, (root._tailRight - root._tailLeft) * track.width)
            height: track.height
            radius: track.radius
            color: root.toneColor
        }

        // Reduce motion: static 30 % tint instead of the moving segments.
        Rectangle {
            visible: root.indeterminate && Theme.reduceMotion
            height: track.height
            width: track.width * 0.3
            radius: track.radius
            color: Qt.alpha(root.toneColor, 0.45)
        }
    }

    // Determinate sheen loop (motion.loopShimmer); stops when hidden, minimised, reduce-motion or not running.
    NumberAnimation {
        target: root
        property: "_sweep"
        from: 0
        to: 1
        duration: Theme.motion.loopShimmer
        loops: Animation.Infinite
        running: root._sheenOn
        easing.type: Easing.Bezier
        easing.bezierCurve: Theme.easing.standard
    }

    // Indeterminate loop (motion.loopPulse): the leading segment accelerates out while the tail eases and
    // contracts. Both edges of a segment share one easing, so widths never go negative.
    SequentialAnimation {
        running: root._moving && root.indeterminate
        loops: Animation.Infinite
        ParallelAnimation {
            NumberAnimation {
                target: root; property: "_leadLeft"; from: -0.35; to: 1.0; duration: root._lead
                easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
            }
            NumberAnimation {
                target: root; property: "_leadRight"; from: 0; to: 1.9; duration: root._lead
                easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
            }
            NumberAnimation {
                target: root; property: "_tailLeft"; from: -2; to: 1.07; duration: root._lead
                easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
            }
            NumberAnimation {
                target: root; property: "_tailRight"; from: 0; to: 1.08; duration: root._lead
                easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
            }
        }
        PauseAnimation { duration: root._cycle - root._lead }
    }

    function _target() { return root._v * track.width }

    function _apply() {
        if (indeterminate) return
        const t = _target()
        grow.stop()
        if (track.width <= 0) {
            fill.width = t          // not laid out yet: nothing to animate from
        } else {
            grow.duration = _v < _last ? Theme.motion.fast : Theme.motion.base
            grow.from = fill.width
            grow.to = t
            grow.restart()
        }
        _last = _v
    }

    on_VChanged: _apply()
    onIndeterminateChanged: {
        if (!indeterminate) _apply()
    }

    Connections {
        target: track
        function onWidthChanged() {
            if (!grow.running && !root.indeterminate) fill.width = root._target()
        }
    }

    Component.onCompleted: {
        fill.width = _target()
        _last = _v
    }
}
