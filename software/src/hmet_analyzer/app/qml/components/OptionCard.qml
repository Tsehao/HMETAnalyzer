import QtQuick
import Theme

// Selectable card with a radio mark, title, optional badge and supporting text.
Rectangle {
    id: root

    property string title: ""
    property string hint: ""
    property string badge: ""
    property bool selected: false
    default property alias details: extra.data

    signal clicked()

    implicitHeight: textColumn.implicitHeight + 2 * Theme.sp2
    height: implicitHeight
    radius: Theme.rMd
    color: selected ? Theme.primarySubtle : (hover.hovered ? Theme.bgSubtle : Theme.bgSurface)
    border.width: 1
    border.color: selected ? Theme.primary : Theme.borderDefault

    Behavior on color { ColorAnimation { duration: Theme.dur(Theme.motion.fast) } }

    activeFocusOnTab: true
    Keys.onSpacePressed: root.clicked()
    Keys.onReturnPressed: root.clicked()

    HoverHandler { id: hover; cursorShape: Qt.PointingHandCursor }
    TapHandler { onTapped: root.clicked() }

    Rectangle {
        x: Theme.sp2
        y: Theme.sp2 + 2
        width: 14
        height: 14
        radius: height / 2
        color: Theme.bgSurface
        border.width: root.selected ? 4 : 1
        border.color: root.selected ? Theme.primary : Theme.borderStrong
    }

    Column {
        id: textColumn
        x: Theme.sp2 + 22
        y: Theme.sp2
        width: root.width - x - Theme.sp2
        spacing: 2

        Item {
            width: parent.width
            height: Math.max(titleText.implicitHeight, badgeItem.visible ? badgeItem.height : 0)

            Text {
                id: titleText
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - (badgeItem.visible ? badgeItem.width + Theme.sp2 : 0)
                elide: Text.ElideRight
                text: root.title
                color: Theme.textPrimary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
                font.weight: Font.DemiBold
            }
            Badge {
                id: badgeItem
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                visible: root.badge !== ""
                text: root.badge
                tone: "success"
            }
        }
        Text {
            width: parent.width
            visible: text !== ""
            wrapMode: Text.WordWrap
            text: root.hint
            color: Theme.textMuted
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
        }
        Column {
            id: extra
            width: parent.width
            spacing: 2
        }
    }

    FocusRing {
        target: root
        targetRadius: Theme.rMd
    }
}
