import QtQuick
import QtQuick.Shapes
import Theme

// Circular progress (D5). The arc and the centre percentage follow `_shown`, which eases
// to `value` with motion.base. Angles: start at 12 o'clock, clockwise.
Item {
    id: root

    property real value: 0                  // 0..1
    property real size: 96
    property real lineWidth: 8
    property string caption: ""

    readonly property real _clamped: Math.max(0, Math.min(1, value))
    // D5 arc sweep and count-up (motion.base).
    property real _shown: _clamped
    Behavior on _shown {
        NumberAnimation { duration: Theme.motion.base; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard }
    }

    width: size
    height: size

    readonly property real _radius: size / 2 - lineWidth / 2

    Shape {
        anchors.fill: parent
        preferredRendererType: Shape.CurveRenderer

        ShapePath {
            strokeColor: Theme.bgSubtle
            strokeWidth: root.lineWidth
            fillColor: "transparent"
            capStyle: ShapePath.FlatCap
            PathAngleArc {
                centerX: root.size / 2
                centerY: root.size / 2
                radiusX: root._radius
                radiusY: root._radius
                startAngle: -90
                sweepAngle: 360
            }
        }

        ShapePath {
            strokeColor: root._shown > 0.001 ? Theme.primary : "transparent"
            strokeWidth: root.lineWidth
            fillColor: "transparent"
            capStyle: ShapePath.RoundCap
            PathAngleArc {
                centerX: root.size / 2
                centerY: root.size / 2
                radiusX: root._radius
                radiusY: root._radius
                startAngle: -90
                sweepAngle: Math.max(0.001, root._shown * 360)
            }
        }
    }

    Item {
        anchors.centerIn: parent
        width: parent.width
        height: pct.implicitHeight + (cap.visible ? cap.implicitHeight : 0)

        Text {
            id: pct
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.top: parent.top
            text: Math.round(root._shown * 100) + "%"
            color: Theme.textPrimary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCardTitle
            font.weight: Font.DemiBold
            font.features: { "tnum": 1 }
        }
        Text {
            id: cap
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.top: pct.bottom
            visible: root.caption !== ""
            text: root.caption
            color: Theme.textMuted
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
        }
    }
}
