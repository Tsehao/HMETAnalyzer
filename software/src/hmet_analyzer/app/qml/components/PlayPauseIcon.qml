import QtQuick
import QtQuick.Shapes
import Theme

// Play / pause glyph. A triangle morphs into two bars (C1, motion `fast`).
// `morph` 0 = play triangle, 1 = pause bars. Each of the two sub-shapes is a
// quad: in the play state the right bar collapses onto the triangle tip, so
// the second bar grows out of the triangle while the first one narrows into place.
Item {
    id: root
    property bool playing: false
    property color color: Theme.textOnPrimary
    property int size: 18

    // 0..1, driven by `playing` through a Behavior (retargets if toggled mid-morph).
    property real morph: playing ? 1 : 0
    Behavior on morph {
        NumberAnimation { duration: Theme.motion.fast; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard } // C1 play/pause morph
    }

    // Interpolated coordinate (fractions of size) between play value a and pause value b.
    function mix(a, b) { return (a + (b - a) * root.morph) * root.size }

    implicitWidth: size
    implicitHeight: size
    width: size
    height: size

    Shape {
        anchors.fill: parent
        antialiasing: true

        // Left element: triangle (play) -> left bar (pause).
        ShapePath {
            strokeColor: "transparent"
            strokeWidth: 0
            fillColor: root.color
            startX: root.mix(0.28, 0.26); startY: root.mix(0.2, 0.2)
            PathLine { x: root.mix(0.28, 0.26); y: root.mix(0.8, 0.8) }
            PathLine { x: root.mix(0.8, 0.44); y: root.mix(0.5, 0.8) }
            PathLine { x: root.mix(0.8, 0.44); y: root.mix(0.5, 0.2) }
        }

        // Right element: collapsed on the triangle tip (play) -> right bar (pause).
        ShapePath {
            strokeColor: "transparent"
            strokeWidth: 0
            fillColor: root.color
            startX: root.mix(0.62, 0.56); startY: root.mix(0.5, 0.2)
            PathLine { x: root.mix(0.62, 0.56); y: root.mix(0.5, 0.8) }
            PathLine { x: root.mix(0.62, 0.74); y: root.mix(0.5, 0.8) }
            PathLine { x: root.mix(0.62, 0.74); y: root.mix(0.5, 0.2) }
        }
    }
}
