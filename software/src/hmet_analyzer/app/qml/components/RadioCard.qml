import QtQuick
import Theme

// RadioCard (sheet .radio-card / .radio). Card: radio circle + title + description (+ optional icon).
// Selected = primary border + primarySubtle background. compact: true gives the plain radio look
// (circle + label only). Grouping and single selection are left to the caller; clicked() fires on press.
Item {
    id: root

    property bool checked: false
    property string title: ""
    property string description: ""
    property string icon: ""
    property bool compact: false

    // Gallery hooks
    property bool forceHover: false
    property bool forceFocus: false

    readonly property bool hot: enabled && (hover.hovered || forceHover)

    signal clicked()

    implicitWidth: compact ? compactRow.implicitWidth : 200
    implicitHeight: compact ? 16 : col.implicitHeight + 24
    width: implicitWidth
    height: implicitHeight
    activeFocusOnTab: true
    opacity: enabled ? 1 : 0.45

    Keys.onSpacePressed: root.clicked()
    Keys.onReturnPressed: root.clicked()

    HoverHandler {
        id: hover
        enabled: root.enabled
    }
    // True while the focus came from a click; cleared when focus leaves.
    property bool _pointerFocus: false
    onActiveFocusChanged: if (!activeFocus) _pointerFocus = false

    TapHandler {
        enabled: root.enabled
        onTapped: {
            // Take focus so a ring left on another card (focus restored there
            // after a dialog closed) does not stay behind the new selection.
            root._pointerFocus = true
            root.forceActiveFocus(Qt.MouseFocusReason)
            root.clicked()
        }
    }

    // The ring marks keyboard focus; a card focused by a click shows only its selection.
    FocusRing {
        target: root
        shown: (root.activeFocus && !root._pointerFocus) || root.forceFocus
        targetRadius: root.compact ? 2 : Theme.rMd
    }

    // Card layout
    Rectangle {
        anchors.fill: parent
        visible: !root.compact
        radius: Theme.rMd
        color: root.checked ? Theme.primarySubtle : (root.hot ? Theme.bgHover : Theme.bgSurface)
        border.width: 1
        border.color: root.checked ? Theme.primary : (root.hot ? Theme.borderStrong : Theme.borderDefault)
        Behavior on color { ColorAnimation { duration: Theme.motion.fast } }
        Behavior on border.color { ColorAnimation { duration: Theme.motion.fast } }
    }

    Column {
        id: col
        visible: !root.compact
        x: 12
        y: 12
        width: root.width - 24
        spacing: 4

        Row {
            spacing: 8
            height: 16

            Rectangle {
                width: 16
                height: 16
                radius: height / 2
                color: Theme.bgSurface
                border.width: root.checked ? 5 : 1.5
                border.color: root.checked ? Theme.primary : (root.hot ? Theme.primary : Theme.borderStrong)
            }
            Icon {
                visible: root.icon !== ""
                name: root.icon
                size: 16
                color: root.checked ? Theme.primary : Theme.textSecondary
            }
            Text {
                height: 16
                verticalAlignment: Text.AlignVCenter
                text: root.title
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsLabel
                font.weight: Font.DemiBold
                color: Theme.textPrimary
            }
        }

        Text {
            visible: root.description !== ""
            width: parent.width
            wrapMode: Text.WordWrap
            text: root.description
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
            color: Theme.textMuted
        }
    }

    // Compact layout: plain radio + label.
    Row {
        id: compactRow
        visible: root.compact
        height: 16
        spacing: 8

        Rectangle {
            width: 16
            height: 16
            radius: height / 2
            color: Theme.bgSurface
            border.width: root.checked ? 5 : 1.5
            border.color: root.checked ? Theme.primary : (root.hot ? Theme.primary : Theme.borderStrong)
        }
        Text {
            height: 16
            verticalAlignment: Text.AlignVCenter
            text: root.title
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            font.weight: Font.Medium
            color: Theme.textPrimary
        }
    }
}
