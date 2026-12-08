import QtQuick
import Theme

// Spotlight composition shared by the onboarding tour and guard hints:
// dim layer with a cut-out, a pulsing ring around the target, a dashed spring arrow
// and a GuideBubble placed beside the target.
// `transitioning` fades the ring, arrow and bubble out and closes the cut-out so a step
// can move; `shown` fades the whole layer. Fill the window (or page) with this item.
Item {
    id: root

    property rect targetRect: Qt.rect(0, 0, 0, 0)
    property bool hasTarget: false
    property string placement: "auto"
    property bool shown: false
    property bool transitioning: false
    property color dimColor: Qt.rgba(0.0588, 0.0902, 0.1647, 0.80)
    property real holeRadius: Theme.rLg
    // White reads on the full tour dim; guards use a light dim and the primary colour.
    property color arrowColor: "#FFFFFF"
    property alias bubble: bubbleItem

    signal backgroundClicked()
    // Forwarded from the bubble (handlers cannot be attached through the alias).
    signal previousRequested()
    signal nextRequested()
    signal finishRequested(bool dontShowAgain)
    signal dismissRequested()
    signal actionRequested()

    readonly property real _gap: 112
    readonly property real _margin: 16
    readonly property real _bw: bubbleItem.width
    readonly property real _bh: bubbleItem.height
    readonly property real _tx: targetRect.x
    readonly property real _ty: targetRect.y
    readonly property real _tr: targetRect.x + targetRect.width
    readonly property real _tb: targetRect.y + targetRect.height
    readonly property real _tcx: targetRect.x + targetRect.width / 2
    readonly property real _tcy: targetRect.y + targetRect.height / 2

    function _fits(side) {
        if (side === "right") return width - _tr >= _bw + _gap + _margin
        if (side === "left") return _tx >= _bw + _gap + _margin
        if (side === "bottom") return height - _tb >= _bh + _gap + _margin
        if (side === "top") return _ty >= _bh + _gap + _margin
        return false
    }
    function _room(side) {
        if (side === "right") return (width - _tr) / Math.max(1, _bw)
        if (side === "left") return _tx / Math.max(1, _bw)
        if (side === "bottom") return (height - _tb) / Math.max(1, _bh)
        return _ty / Math.max(1, _bh)
    }

    // "center" (no target), "inside" (target too large to sit beside), or a side.
    readonly property string side: {
        if (!hasTarget)
            return "center"
        if (placement !== "auto" && _fits(placement))
            return placement
        let best = ""
        let bestRoom = -1
        for (const s of ["right", "left", "bottom", "top"]) {
            if (_fits(s) && _room(s) > bestRoom) {
                best = s
                bestRoom = _room(s)
            }
        }
        return best === "" ? "inside" : best
    }

    function _clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)) }

    readonly property real bubbleX: {
        if (side === "right") return _tr + _gap
        if (side === "left") return _tx - _gap - _bw
        if (side === "top" || side === "bottom")
            return _clamp(_tcx - _bw / 2, _margin, width - _bw - _margin)
        if (side === "inside")
            return _clamp(_tr - _bw - 24, _margin, width - _bw - _margin)
        return (width - _bw) / 2
    }
    readonly property real bubbleY: {
        if (side === "right" || side === "left")
            return _clamp(_tcy - _bh * 0.4, _margin, height - _bh - _margin)
        if (side === "bottom") return _tb + _gap
        if (side === "top") return _ty - _gap - _bh
        if (side === "inside")
            return _clamp(_tb - _bh - 24, _margin, height - _bh - _margin)
        return (height - _bh) / 2
    }

    readonly property bool _arrowShown: side !== "center" && side !== "inside"
    readonly property point _arrowFrom: {
        if (side === "right") return Qt.point(bubbleX - 8, _clamp(_tcy, bubbleY + 28, bubbleY + _bh - 28))
        if (side === "left") return Qt.point(bubbleX + _bw + 8, _clamp(_tcy, bubbleY + 28, bubbleY + _bh - 28))
        if (side === "bottom") return Qt.point(_clamp(_tcx, bubbleX + 36, bubbleX + _bw - 36), bubbleY - 8)
        return Qt.point(_clamp(_tcx, bubbleX + 36, bubbleX + _bw - 36), bubbleY + _bh + 8)
    }
    readonly property point _arrowTo: {
        if (side === "right") return Qt.point(_tr + 6, _clamp(_arrowFrom.y, _ty + 10, _tb - 10))
        if (side === "left") return Qt.point(_tx - 6, _clamp(_arrowFrom.y, _ty + 10, _tb - 10))
        if (side === "bottom") return Qt.point(_clamp(_arrowFrom.x, _tx + 10, _tr - 10), _tb + 6)
        return Qt.point(_clamp(_arrowFrom.x, _tx + 10, _tr - 10), _ty - 6)
    }

    visible: opacity > 0
    opacity: shown ? 1 : 0
    Behavior on opacity {
        NumberAnimation { duration: Theme.fade(Theme.motion.page); easing.type: Easing.OutCubic }
    }

    // Blocks the page underneath while the hint is up.
    MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.AllButtons
        hoverEnabled: true
        onClicked: root.backgroundClicked()
        onWheel: (wheel) => { wheel.accepted = true }
    }

    SpotlightMask {
        anchors.fill: parent
        holeRect: root.targetRect
        hasHole: root.hasTarget
        holeRadius: root.holeRadius
        dimColor: root.dimColor
        closed: root.transitioning
    }

    Item {
        id: decor
        anchors.fill: parent
        opacity: root.transitioning ? 0 : 1
        Behavior on opacity {
            NumberAnimation {
                duration: root.transitioning ? Theme.fade(Theme.motion.fast) : Theme.fade(Theme.motion.base)
                easing.type: Easing.OutCubic
            }
        }

        // Highlight ring + a soft pulse growing out of it.
        Rectangle {
            visible: root.hasTarget
            x: root._tx
            y: root._ty
            width: root.targetRect.width
            height: root.targetRect.height
            radius: root.holeRadius
            color: "transparent"
            border.width: 2
            border.color: Theme.primary
        }
        Rectangle {
            id: pulse
            visible: root.hasTarget && !Theme.reduceMotion
            property real grow: 0
            x: root._tx - grow
            y: root._ty - grow
            width: root.targetRect.width + 2 * grow
            height: root.targetRect.height + 2 * grow
            radius: root.holeRadius + grow
            color: "transparent"
            border.width: 2
            border.color: Theme.primary
            opacity: 0.55 * (1 - grow / 10)
            SequentialAnimation on grow {
                running: pulse.visible && root.visible
                loops: Animation.Infinite
                NumberAnimation { from: 0; to: 10; duration: Theme.motion.loopPulse; easing.type: Easing.OutCubic }
                PauseAnimation { duration: 200 }
            }
        }

        SpringArrow {
            anchors.fill: parent
            visible: root._arrowShown
            from: root._arrowFrom
            to: root._arrowTo
            color: root.arrowColor
        }

        GuideBubble {
            id: bubbleItem
            x: root.bubbleX
            y: root.bubbleY
            onPreviousRequested: root.previousRequested()
            onNextRequested: root.nextRequested()
            onFinishRequested: (dontShow) => root.finishRequested(dontShow)
            onDismissRequested: root.dismissRequested()
            onActionRequested: root.actionRequested()
            transform: Translate {
                y: root.transitioning ? 6 : 0
                Behavior on y { NumberAnimation { duration: Theme.dur(Theme.motion.base); easing.type: Easing.OutCubic } }
            }
        }
    }
}
