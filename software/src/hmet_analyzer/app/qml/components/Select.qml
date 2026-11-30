import QtQuick
import Theme

// Select (sheet .select + .opt list). Closed field: optional swatch, value, chevron.
// model: list of strings or objects { text, swatch?, disabled? }. Opens a Popover list (row 32 px).
// Keys: Space/Enter open (or choose the highlighted row), Up/Down move, Esc closes.
Item {
    id: root

    property var model: []
    property int currentIndex: -1
    property string placeholderText: ""
    property string errorText: ""

    // Gallery hooks
    property bool forceHover: false
    property bool forceFocus: false

    property int highlighted: -1

    readonly property bool opened: menu.opened
    readonly property bool hot: enabled && (hover.hovered || forceHover)
    readonly property bool hasError: errorText !== ""
    readonly property var currentItem: (currentIndex >= 0 && currentIndex < model.length) ? model[currentIndex] : null
    readonly property string currentText: currentItem !== null ? textOf(currentItem) : ""

    signal activated(int index)

    function textOf(m) {
        if (typeof m === "string")
            return m
        return (m && m.text !== undefined) ? m.text : ""
    }
    function swatchOf(m) {
        return (m && typeof m === "object" && m.swatch !== undefined) ? m.swatch : ""
    }
    function disabledOf(m) {
        return (m && typeof m === "object" && m.disabled === true)
    }

    function openMenu() {
        if (!enabled || menu.opened)
            return
        highlighted = -1
        menu.open()
    }
    function toggleMenu() {
        if (menu.opened)
            menu.close()
        else
            openMenu()
    }
    function choose(i) {
        if (i < 0 || i >= model.length || disabledOf(model[i]))
            return
        currentIndex = i
        menu.close()
        activated(i)
    }
    function moveHighlight(d) {
        const n = model.length
        if (n === 0)
            return
        let i = highlighted >= 0 ? highlighted : (currentIndex >= 0 ? currentIndex : (d > 0 ? -1 : 0))
        for (let k = 0; k < n; ++k) {
            i = (i + d + n) % n
            if (!disabledOf(model[i])) {
                highlighted = i
                return
            }
        }
    }

    implicitWidth: 220
    implicitHeight: column.implicitHeight
    activeFocusOnTab: true
    opacity: enabled ? 1 : 0.45

    Keys.onPressed: (event) => {
        if (!enabled)
            return
        switch (event.key) {
        case Qt.Key_Space:
        case Qt.Key_Return:
        case Qt.Key_Enter:
            if (menu.opened && highlighted >= 0)
                choose(highlighted)
            else
                toggleMenu()
            break
        case Qt.Key_Down:
            if (menu.opened) moveHighlight(1)
            else openMenu()
            break
        case Qt.Key_Up:
            if (menu.opened) moveHighlight(-1)
            break
        case Qt.Key_Escape:
            if (menu.opened) menu.close()
            break
        default:
            return
        }
        event.accepted = true
    }

    Column {
        id: column
        width: root.width
        spacing: 6

        Rectangle {
            id: field
            width: column.width
            height: 36
            radius: Theme.rSm
            color: Theme.bgSurface
            border.width: 1
            border.color: root.hasError ? Theme.danger
                : menu.opened ? Theme.primary
                : root.hot ? Theme.borderStrong
                : Theme.borderDefault
            Behavior on border.color { ColorAnimation { duration: Theme.motion.fast } }

            HoverHandler {
                id: hover
                enabled: root.enabled
            }
            TapHandler {
                enabled: root.enabled
                onTapped: {
                    root.forceActiveFocus()
                    root.toggleMenu()
                }
            }

            Rectangle {
                id: dot
                x: 10
                anchors.verticalCenter: parent.verticalCenter
                width: 8
                height: 8
                radius: 4
                visible: root.swatchOf(root.currentItem) !== ""
                color: root.swatchOf(root.currentItem) !== "" ? root.swatchOf(root.currentItem) : "transparent"
            }

            Text {
                id: valueText
                x: dot.visible ? dot.x + dot.width + 8 : 10
                width: chevron.x - x - 8
                anchors.verticalCenter: parent.verticalCenter
                elide: Text.ElideRight
                text: root.currentIndex >= 0 ? root.currentText : root.placeholderText
                color: root.currentIndex >= 0 ? Theme.textPrimary : Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsControl
            }

            Icon {
                id: chevron
                x: field.width - width - 10
                anchors.verticalCenter: parent.verticalCenter
                name: "chev-down"
                size: 16
                color: Theme.textMuted
                // B6-related chevron turn (base)
                rotation: menu.opened ? 180 : 0
                Behavior on rotation {
                    NumberAnimation {
                        duration: Theme.motion.base
                        easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
                    }
                }
            }

            FocusRing {
                target: field
                shown: root.activeFocus && !menu.opened
                targetRadius: Theme.rSm
            }
        }

        Row {
            visible: root.hasError
            spacing: 4

            Icon {
                name: "alert"
                size: 12
                color: Theme.danger
            }
            Text {
                text: root.errorText
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
                color: Theme.danger
            }
        }
    }

    // B6 list popover, anchored under the field.
    Popover {
        id: menu
        parent: field
        align: "left"
        gap: 4
        width: field.width

        Column {
            width: parent.width
            // No gaps between rows: crossing a gap used to clear the highlight for a
            // moment and made the hover box flash from row to row.
            spacing: 0

            // The highlight clears only when the pointer leaves the whole list.
            HoverHandler {
                onHoveredChanged: if (!hovered) root.highlighted = -1
            }

            Repeater {
                model: root.model
                delegate: Rectangle {
                    id: row
                    required property var modelData
                    required property int index

                    readonly property bool isSelected: index === root.currentIndex
                    readonly property bool isDisabled: root.disabledOf(modelData)
                    // One highlight source for mouse and keyboard. A HoverHandler keeps its
                    // hovered state across a popup close, which lit an untouched row on reopen.
                    readonly property bool lit: !isDisabled && index === root.highlighted

                    width: parent.width
                    height: 32
                    radius: Theme.rSm
                    // The hover box follows the pointer at once (no colour fade), so
                    // it never trails behind or blinks between rows.
                    color: isSelected ? Theme.primarySubtle : (lit ? Theme.bgHover : "transparent")

                    MouseArea {
                        anchors.fill: parent
                        enabled: !row.isDisabled
                        hoverEnabled: true
                        // Only real pointer movement moves the highlight, and not while the
                        // menu is still scaling open (rows are moving under the pointer).
                        onPositionChanged: if (menu.opened) root.highlighted = row.index
                        onClicked: root.choose(row.index)
                    }

                    Rectangle {
                        id: rowDot
                        x: 10
                        anchors.verticalCenter: parent.verticalCenter
                        width: 8
                        height: 8
                        radius: 4
                        visible: root.swatchOf(row.modelData) !== ""
                        color: root.swatchOf(row.modelData) !== "" ? root.swatchOf(row.modelData) : "transparent"
                    }

                    Text {
                        x: rowDot.visible ? rowDot.x + 16 : 10
                        width: check.visible ? check.x - x - 8 : parent.width - x - 10
                        anchors.verticalCenter: parent.verticalCenter
                        elide: Text.ElideRight
                        text: root.textOf(row.modelData)
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsControl
                        font.weight: row.isSelected ? Theme.weightSemibold : Theme.weightRegular
                        color: row.isDisabled ? Theme.textMuted : (row.isSelected ? Theme.primary : Theme.textPrimary)
                    }

                    Icon {
                        id: check
                        visible: row.isSelected
                        x: row.width - width - 10
                        anchors.verticalCenter: parent.verticalCenter
                        name: "check"
                        size: 14
                        color: Theme.primary
                    }
                }
            }
        }
    }
}
