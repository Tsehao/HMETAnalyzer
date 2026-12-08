import QtQuick
import Theme

// Wizard step indicator. Steps before `_done` are done (success circle + check),
// `currentIndex` is the current step (primary circle), the rest are pending.
// doneCount -1 means "all steps before currentIndex are done".
Row {
    id: root

    property var model: []                  // array of strings
    property int currentIndex: 0
    property int doneCount: -1
    readonly property int _done: doneCount < 0 ? currentIndex : doneCount

    signal activated(int index)

    spacing: 0

    Repeater {
        model: root.model
        delegate: Item {
            id: step
            required property var modelData
            required property int index
            readonly property string _st: index < root._done ? "done"
                                          : (index === root.currentIndex ? "current" : "pending")
            readonly property bool _last: index === root.model.length - 1

            width: content.width + (step._last ? 0 : connector.width + 2 * Theme.sp2)
            height: 24

            Item {
                id: content
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                width: circle.width + Theme.sp2 + label.implicitWidth
                height: circle.height

                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: root.activated(step.index)
                }

                Rectangle {
                    id: circle
                    anchors.left: parent.left
                    anchors.verticalCenter: parent.verticalCenter
                    width: 24
                    height: 24
                    radius: height / 2
                    color: step._st === "done" ? Theme.primary
                           : step._st === "current" ? Theme.primary
                           : Theme.bgSurface
                    border.width: step._st === "pending" ? 1.5 : 0
                    border.color: Theme.borderStrong
                    Behavior on color { ColorAnimation { duration: Theme.motion.base } }

                    CheckMark {
                        anchors.centerIn: parent
                        width: 12
                        height: 12
                        color: Theme.textOnPrimary
                        drawn: step._st === "done"
                        animated: false   // D6 animated fill is P2
                        visible: step._st === "done"
                    }

                    Text {
                        anchors.centerIn: parent
                        visible: step._st !== "done"
                        text: step.index + 1
                        color: step._st === "current" ? Theme.textOnPrimary : Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                        font.weight: Font.DemiBold
                        Behavior on color { ColorAnimation { duration: Theme.motion.base } }
                    }
                }

                Text {
                    id: label
                    anchors.left: circle.right
                    anchors.leftMargin: Theme.sp2
                    anchors.verticalCenter: parent.verticalCenter
                    text: step.modelData
                    color: step._st === "done" ? Theme.textSecondary
                           : step._st === "current" ? Theme.primary
                           : Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsControl
                    font.weight: step._st === "current" ? Theme.weightSemibold : Theme.weightMedium
                    Behavior on color { ColorAnimation { duration: Theme.motion.base } }
                }
            }

            // Connector to the next step; green once the step before it is done.
            Rectangle {
                id: connector
                visible: !step._last
                anchors.left: content.right
                anchors.leftMargin: Theme.sp2
                anchors.verticalCenter: parent.verticalCenter
                width: visible ? 32 : 0
                height: 2
                radius: 1
                color: step.index < root._done ? Theme.primary : Theme.borderDefault
                Behavior on color { ColorAnimation { duration: Theme.motion.base } }
            }
        }
    }
}
