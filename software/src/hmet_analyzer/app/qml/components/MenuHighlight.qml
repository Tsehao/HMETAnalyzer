import QtQuick
import Theme

// One hover block behind the rows of a menu (audit item M7). Put it under the rows, in the same
// coordinates as they are (a sibling of their Column, not a child of it), and point `target` at the
// highlighted row item (null for none):
//   Item {
//       width: parent.width; height: rows.height
//       MenuHighlight { width: parent.width; target: list.highlighted >= 0 ? rep.itemAt(list.highlighted) : null }
//       Column { id: rows; Repeater { id: rep; ... } }
//   }
// Another row: the block slides there, y and height together (motion.instant, standard easing),
// from wherever it is. From no row: it appears on the row with a short fade and never slides in
// from where it last was. No row: it fades out where it is. Reduced motion: it jumps, fades only.
Rectangle {
    id: root

    property Item target: null
    // True while the block shows a row (a move from here slides).
    property bool _shown: false

    radius: Theme.rSm
    color: Theme.bgHover
    opacity: _shown ? 1 : 0
    height: 0
    Behavior on opacity {
        NumberAnimation { duration: Theme.fade(Theme.motion.instant); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard }
    }

    function _place() {
        const t = root.target
        if (!t) {
            root._shown = false
            return
        }
        if (!root._shown || Theme.reduceMotion) {
            slide.stop()
            root.y = t.y
            root.height = t.height
        } else {
            slide.toY = t.y
            slide.toH = t.height
            slide.restart()
        }
        root._shown = true
    }

    onTargetChanged: _place()

    // A row that moves or resizes while it is lit (detail text arriving) carries the block.
    Connections {
        target: root.target
        ignoreUnknownSignals: true
        function onYChanged() { if (!slide.running) root.y = root.target.y }
        function onHeightChanged() { if (!slide.running) root.height = root.target.height }
    }

    ParallelAnimation {
        id: slide
        property real toY: 0
        property real toH: 0
        NumberAnimation {
            target: root; property: "y"; to: slide.toY
            duration: Theme.move(Theme.motion.instant); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
        }
        NumberAnimation {
            target: root; property: "height"; to: slide.toH
            duration: Theme.move(Theme.motion.instant); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
        }
    }
}
