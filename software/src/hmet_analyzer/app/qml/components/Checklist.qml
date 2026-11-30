import QtQuick
import QtQuick.Shapes
import Theme

// Check list rows. model: array of {text, detail, state}; state is
// pending | running | passed | failed | warning.
Column {
    id: root

    property var model: []
    readonly property bool _alive: visible && (Window.window ? Window.window.visibility !== Window.Minimized : true)

    width: 420

    Repeater {
        model: root.model
        delegate: Item {
            id: row
            required property var modelData
            required property int index
            readonly property string _st: modelData.state || "pending"

            width: root.width
            height: 40

            // State icon circle (22 px).
            Rectangle {
                id: ci
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                width: 22
                height: 22
                radius: 11
                color: row._st === "passed" ? Theme.successSubtle
                       : row._st === "failed" ? Theme.dangerSubtle
                       : row._st === "warning" ? Theme.warningSubtle
                       : row._st === "running" ? Theme.primarySubtle
                       : Theme.bgSubtle
                Behavior on color { ColorAnimation { duration: Theme.motion.base } }

                // passed: success tick drawn on.
                CheckMark {
                    anchors.centerIn: parent
                    width: 12
                    height: 12
                    color: Theme.success
                    visible: row._st === "passed"
                    drawn: row._st === "passed"
                }

                Icon {
                    anchors.centerIn: parent
                    visible: row._st === "failed" || row._st === "warning"
                    name: row._st === "failed" ? "x" : "alert"
                    size: 14
                    color: row._st === "failed" ? Theme.danger : Theme.warning
                }

                // running: small spinning arc (stops under reduce motion).
                Item {
                    id: spinner
                    anchors.centerIn: parent
                    width: 14
                    height: 14
                    visible: row._st === "running"

                    Shape {
                        anchors.fill: parent
                        preferredRendererType: Shape.CurveRenderer
                        ShapePath {
                            strokeColor: Theme.primary
                            strokeWidth: 2
                            fillColor: "transparent"
                            capStyle: ShapePath.RoundCap
                            PathAngleArc {
                                centerX: 7
                                centerY: 7
                                radiusX: 5.5
                                radiusY: 5.5
                                startAngle: 0
                                sweepAngle: 270
                            }
                        }
                    }

                    // Spinner loop (motion.loopShimmer), off under reduce motion and when hidden.
                    NumberAnimation on rotation {
                        running: row._st === "running" && root._alive && !Theme.reduceMotion
                        from: 0
                        to: 360
                        duration: Theme.motion.loopShimmer
                        loops: Animation.Infinite
                    }
                }
            }

            Text {
                id: name
                anchors.left: ci.right
                anchors.leftMargin: Theme.sp2 + 2
                anchors.right: detail.left
                anchors.rightMargin: Theme.sp2
                anchors.verticalCenter: parent.verticalCenter
                text: row.modelData.text
                elide: Text.ElideRight
                color: Theme.textPrimary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsLabel
                font.weight: Font.DemiBold
            }

            Text {
                id: detail
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                text: row.modelData.detail || ""
                color: row._st === "failed" ? Theme.danger : Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
                Behavior on color { ColorAnimation { duration: Theme.motion.base } }
            }

            Rectangle {
                visible: row.index < root.model.length - 1
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 1
                color: Theme.borderDefault
            }
        }
    }
}
