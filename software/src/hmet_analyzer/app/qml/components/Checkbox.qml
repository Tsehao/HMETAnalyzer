import QtQuick
import Theme

// Checkbox (sheet .checkbox): 16 px box, radius 4, 1.5 px borderStrong border.
// checkState: Qt.Unchecked | Qt.PartiallyChecked (indeterminate, white 8 px bar) | Qt.Checked.
// checked mirrors checkState === Qt.Checked. toggled(bool) fires on user toggles.
// B5: the fill pops (scale 0.8 -> 1, fast) and the tick draws on (fast) when checked.
Item {
    id: root

    property int checkState: Qt.Unchecked
    property bool checked: false
    property string text: ""
    // Label colour: the light-theme text by default; set it on dark surfaces (tour footer).
    property color textColor: Theme.textPrimary
    // onDark: light accent and dark tick for the tour footer, which sits on the dim.
    property bool onDark: false
    readonly property color accentColor: onDark ? "#E7EBF1" : Theme.primary
    readonly property color accentHotColor: onDark ? "#FFFFFF" : Theme.primaryHover
    readonly property color tickColor: onDark ? "#111827" : Theme.textOnPrimary

    // Gallery hooks
    property bool forceHover: false
    property bool forceFocus: false

    readonly property bool partial: checkState === Qt.PartiallyChecked
    readonly property bool isOn: checkState === Qt.Checked || partial
    readonly property bool hot: enabled && (hover.hovered || forceHover)

    signal toggled(bool checked)

    function flip() {
        checkState = (checkState === Qt.Checked) ? Qt.Unchecked : Qt.Checked
        toggled(checkState === Qt.Checked)
    }

    onCheckStateChanged: checked = (checkState === Qt.Checked)
    onCheckedChanged: {
        if (checked !== (checkState === Qt.Checked))
            checkState = checked ? Qt.Checked : Qt.Unchecked
    }

    implicitWidth: row.implicitWidth
    implicitHeight: 16
    width: implicitWidth
    height: implicitHeight
    activeFocusOnTab: true
    opacity: enabled ? 1 : 0.45

    Keys.onSpacePressed: root.flip()

    HoverHandler {
        id: hover
        enabled: root.enabled
    }
    TapHandler {
        enabled: root.enabled
        onTapped: root.flip()
    }

    Row {
        id: row
        height: 16
        spacing: 8

        Rectangle {
            id: box
            width: 16
            height: 16
            radius: Theme.rXs
            color: root.enabled ? Theme.bgSurface : Theme.bgSubtle
            border.width: 1.5
            border.color: root.isOn ? (root.hot ? root.accentHotColor : root.accentColor)
                : (root.hot ? Theme.textSecondary : Theme.borderStrong)
            Behavior on border.color { ColorAnimation { duration: Theme.motion.fast } }

            // B5 fill pop: scale 0.8 -> 1 (fast)
            Rectangle {
                id: fill
                anchors.fill: parent
                anchors.margins: 0
                radius: 3
                color: root.hot ? root.accentHotColor : root.accentColor
                scale: root.isOn ? 1 : 0.8
                opacity: root.isOn ? 1 : 0
                Behavior on scale { NumberAnimation { duration: Theme.motion.fast; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.emphasized } }
                Behavior on opacity { NumberAnimation { duration: Theme.motion.fast } }
            }

            // Tick, drawn on via progress p (B5 tick draw-on, fast).
            Canvas {
                id: tick
                anchors.fill: parent
                property real p: root.checkState === Qt.Checked ? 1 : 0
                Behavior on p { NumberAnimation { duration: Theme.motion.fast } }
                onPChanged: requestPaint()
                Component.onCompleted: requestPaint()
                onPaint: {
                    var ctx = getContext("2d")
                    ctx.reset()
                    if (tick.p <= 0)
                        return
                    var d = tick.p * 11.41
                    var x0 = 4.2, y0 = 8.4, x1 = 6.9, y1 = 11.1, x2 = 11.8, y2 = 5.3
                    ctx.strokeStyle = root.tickColor
                    ctx.lineWidth = 2.2
                    ctx.lineCap = "round"
                    ctx.lineJoin = "round"
                    ctx.beginPath()
                    ctx.moveTo(x0, y0)
                    if (d <= 3.82) {
                        var t = d / 3.82
                        ctx.lineTo(x0 + (x1 - x0) * t, y0 + (y1 - y0) * t)
                    } else {
                        ctx.lineTo(x1, y1)
                        var t2 = (d - 3.82) / 7.59
                        ctx.lineTo(x1 + (x2 - x1) * t2, y1 + (y2 - y1) * t2)
                    }
                    ctx.stroke()
                }
            }

            // Indeterminate bar (white 8 x 2).
            Rectangle {
                anchors.centerIn: parent
                width: 8
                height: 2
                radius: 1
                color: Theme.textOnPrimary
                visible: root.partial
            }

            FocusRing {
                target: box
                shown: root.activeFocus || root.forceFocus
                targetRadius: 4
            }
        }

        Text {
            visible: root.text !== ""
            height: 16
            verticalAlignment: Text.AlignVCenter
            text: root.text
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsControl
            color: root.textColor
        }
    }
}
