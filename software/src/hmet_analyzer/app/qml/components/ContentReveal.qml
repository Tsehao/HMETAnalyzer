import QtQuick
import Theme

// Content fade for a height reveal (audit item M10, spec B7). The height animation stays where it
// is; this times the content's opacity around it, so the space opens before the content shows:
//   Item { id: reveal; clip: true; height: open ? body.height : 0; Behavior on height {...}
//          Column { id: body } }
//   ContentReveal { target: body; shown: open; duration: Theme.motion.base }   // the height token
// Open: waits half the height animation, then fades in (motion.fast, decelerate).
// Close: fades out in the first 30% of the height animation (accelerate).
// Interrupted (M9): carries on from the current opacity; content already partly shown fades in
// without the wait. Reduced motion: no wait (Theme.move is 0), a short fade only.
// The target's opacity belongs to this helper: do not bind it elsewhere.
Item {
    id: root

    property Item target: null
    property bool shown: false
    // Duration token of the height animation this fade sits in.
    property int duration: Theme.motion.base

    visible: false
    width: 0
    height: 0

    property bool _ready: false

    function _run() {
        if (!target)
            return
        if (!_ready) {
            target.opacity = shown ? 1 : 0
            return
        }
        if (shown) {
            hideAnim.stop()
            wait.duration = target.opacity > 0.01 ? 0 : Theme.move(root.duration) / 2
            showAnim.restart()
        } else {
            showAnim.stop()
            hideAnim.restart()
        }
    }

    onShownChanged: _run()
    onTargetChanged: {
        if (target && !_ready)
            target.opacity = shown ? 1 : 0
    }
    Component.onCompleted: {
        if (target)
            target.opacity = shown ? 1 : 0
        _ready = true
    }

    SequentialAnimation {
        id: showAnim
        PauseAnimation { id: wait; duration: 0 }
        NumberAnimation {
            target: root.target; property: "opacity"; to: 1
            duration: Theme.fade(Theme.motion.fast); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
        }
    }
    NumberAnimation {
        id: hideAnim
        target: root.target; property: "opacity"; to: 0
        duration: Theme.fade(Math.round(root.duration * 0.3)); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
    }
}
