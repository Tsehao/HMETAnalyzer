import QtQuick
import QtQuick.Layouts
import Theme

// Card (sheet .card / .card-head / .card-body): bgSurface, 1 px borderDefault, radius rLg, no shadow.
// Header is shown when title, count or actions are given.
//   Card { title: "Recordings"; count: "3"; actions: [ IconButton {...}, Button {...} ]
//          Text { text: "body" } }
Rectangle {
    id: root

    property string title: ""
    property string count: ""
    // Header actions (icon buttons, small buttons, text links). Assign a list: actions: [a, b]
    property alias actions: actionsRow.data
    // Body content (default slot).
    default property alias content: bodyCol.data

    readonly property bool hasHeader: title !== "" || count !== "" || actionsRow.children.length > 0
    readonly property real headHeight: hasHeader ? headRow.height + 24 : 0

    implicitWidth: 320
    // Implicit, so Layout parents keep following content that arrives after creation.
    implicitHeight: headBox.height + bodyBox.height
    color: Theme.bgSurface
    radius: Theme.rLg
    border.width: 1
    border.color: Theme.borderDefault

    // Internal layout is declared through data: so it is not captured by the default content slot.
    data: [
        Item {
            id: headBox
            width: root.width
            height: root.headHeight
            visible: root.hasHeader

            RowLayout {
                id: headRow
                x: 16
                y: 14
                width: headBox.width - 32
                spacing: Theme.sp2

                Text {
                    Layout.fillWidth: true
                    text: root.title
                    elide: Text.ElideRight
                    font.family: Theme.fontDisplay
                    font.pixelSize: Theme.fsSection
                    font.weight: Theme.weightSemibold
                    color: Theme.textPrimary
                }
                Text {
                    visible: root.count !== ""
                    text: root.count
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                    font.weight: Theme.weightMedium
                    font.features: { "tnum": 1 }
                    color: Theme.textMuted
                }
                Row {
                    id: actionsRow
                    spacing: Theme.sp2
                    Layout.alignment: Qt.AlignVCenter
                }
            }
        },
        Item {
            id: bodyBox
            y: headBox.height
            width: root.width
            height: bodyCol.height + (root.hasHeader ? 0 : 16) + 16

            Column {
                id: bodyCol
                x: 16
                y: root.hasHeader ? 0 : 16
                width: bodyBox.width - 32
                spacing: Theme.sp3
            }
        }
    ]
}
