import QtQuick
import Theme

// Run Monitor pipeline step (D4). stepState: pending | running | done | error.
// showConnector draws a line after the chip that fills to success when the step is done.
Item {
    id: root

    property string text: ""
    property string stepState: "pending"
    property bool showConnector: true

    readonly property bool _alive: visible && (Window.window ? Window.window.visibility !== Window.Minimized : true)
    readonly property color _border: stepState === "done" ? Qt.alpha(Theme.success, 0.35)
                                    : stepState === "error" ? Qt.alpha(Theme.danger, 0.35)
                                    : stepState === "running" ? Theme.primaryBorder
                                    : Theme.borderDefault
    readonly property color _fg: stepState === "done" ? Theme.success
                                : stepState === "error" ? Theme.danger
                                : stepState === "running" ? Theme.primary
                                : Theme.textSecondary
    readonly property bool _hasGlyph: stepState !== "pending"

    implicitWidth: chip.width + (showConnector ? 26 : 0)
    implicitHeight: 30

    Rectangle {
        id: chip
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        height: 30
        width: content.width + 2 * Theme.sp3
        radius: Theme.rMd
        clip: true
        border.width: 1
        border.color: root._border
        color: root.stepState === "done" ? Theme.successSubtle
              : root.stepState === "error" ? Theme.dangerSubtle
              : root.stepState === "running" ? Theme.primarySubtle
              : Theme.bgSurface
        Behavior on color { ColorAnimation { duration: Theme.motion.emphasis; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.emphasized } }
        Behavior on border.color { ColorAnimation { duration: Theme.motion.emphasis; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.emphasized } }

        // D4 running: shimmering border sheen (a band sweeps across the chip, motion.loopShimmer).
        Rectangle {
            id: sheen
            visible: root.stepState === "running" && !Theme.reduceMotion
            width: chip.width * 0.45
            height: chip.height
            x: -width
            gradient: Gradient {
                orientation: Gradient.Horizontal
                GradientStop { position: 0.0; color: Qt.alpha(Theme.primary, 0) }
                GradientStop { position: 0.5; color: Qt.alpha(Theme.primary, 0.28) }
                GradientStop { position: 1.0; color: Qt.alpha(Theme.primary, 0) }
            }
            NumberAnimation on x {
                running: root._alive && root.stepState === "running" && !Theme.reduceMotion
                from: -sheen.width
                to: chip.width
                duration: Theme.motion.loopShimmer
                loops: Animation.Infinite
            }
        }

        Item {
            id: content
            anchors.centerIn: parent
            width: label.x + label.implicitWidth
            height: 14

            // Status glyph (12 px): spinner while running, check when done, x on error.
            Item {
                id: glyph
                anchors.verticalCenter: parent.verticalCenter
                width: 12
                height: 12
                visible: root._hasGlyph

                CheckMark {
                    anchors.fill: parent
                    color: Theme.success
                    drawn: root.stepState === "done"
                    visible: root.stepState === "done"
                }

                Icon {
                    anchors.centerIn: parent
                    visible: root.stepState === "running"
                    name: "refresh"
                    size: 12
                    color: Theme.primary
                    // Spinner while running (stops under reduce motion or when hidden).
                    NumberAnimation on rotation {
                        running: root._alive && root.stepState === "running" && !Theme.reduceMotion
                        from: 0
                        to: 360
                        duration: Theme.motion.loopShimmer
                        loops: Animation.Infinite
                    }
                }

                Icon {
                    anchors.centerIn: parent
                    visible: root.stepState === "error"
                    name: "x"
                    size: 12
                    color: Theme.danger
                }
            }

            Text {
                id: label
                x: root._hasGlyph ? 18 : 0
                anchors.verticalCenter: parent.verticalCenter
                text: root.text
                color: root._fg
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsControlSm
                font.weight: Theme.weightSemibold
                Behavior on color { ColorAnimation { duration: Theme.motion.emphasis; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.emphasized } }
            }
        }
    }

    // Connector after the chip: track + fill that grows to full when done (D4, motion.emphasis).
    Item {
        id: connector
        visible: root.showConnector
        anchors.left: chip.right
        anchors.leftMargin: 8
        anchors.verticalCenter: parent.verticalCenter
        width: 18
        height: 2

        Rectangle {
            anchors.fill: parent
            radius: 1
            color: Theme.borderDefault
        }
        Rectangle {
            id: connFill
            height: parent.height
            radius: 1
            width: root.stepState === "done" ? parent.width : 0
            color: Theme.success
            Behavior on width { NumberAnimation { duration: Theme.motion.emphasis; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.emphasized } }
        }
    }
}
