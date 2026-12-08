import QtQuick
import QtQuick.Layouts
import Theme

// Select (sheet .select + .opt list). Closed field: optional swatch, value, chevron.
// model: list of strings or objects { text, swatch?, disabled?, detail?, stamp? }. Opens a Popover
// list (row 32 px). A row with `detail` gets a second, muted line (44 px) saying what the item is
// and when it was made; `stamp` (a short time) sits at the right end of the closed field, so two
// items with the same name stay apart. The list widens to fit its rows (up to 460 px).
// Keys: Space/Enter open (or choose the highlighted row), Up/Down move, Esc closes.
// manageable: every row gets a minus (two clicks remove it) and the list ends with
// "+ addLabel", which turns into a name field. The owner applies the change and
// binds currentIndex; the control never sets currentIndex itself in this mode.
// A removed row bursts into particles once it has left the model (the owner may
// ask first); with the list closed by then, the field bursts instead.
Item {
    id: root

    property var model: []
    property int currentIndex: -1
    property string placeholderText: ""
    property string errorText: ""

    property bool manageable: false
    // "sm": a 30 px field for the compact settings area of a side panel.
    property string size: "md"
    property string addLabel: qsTr("Add")
    property string addPlaceholder: ""
    property string removeTooltip: qsTr("Remove")
    property bool busy: false
    property string menuAlign: "left"
    property real menuMinWidth: 0
    property bool adding: false

    signal addRequested(string name)
    signal removeRequested(int index)

    // Gallery hooks
    property bool forceHover: false
    property bool forceFocus: false

    property int highlighted: -1
    // The row whose removal was confirmed, until it leaves the model.
    property string _removingText: ""
    property real _removingY: 0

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
    function detailOf(m) {
        return (m && typeof m === "object" && m.detail) ? String(m.detail) : ""
    }
    function stampOf(m) {
        return (m && typeof m === "object" && m.stamp) ? String(m.stamp) : ""
    }
    readonly property bool hasDetails: {
        for (let i = 0; i < model.length; ++i)
            if (detailOf(model[i]) !== "")
                return true
        return false
    }
    // Widest row (name or detail line) plus padding, so names are not cut short.
    readonly property real _rowsWidth: {
        let w = 0
        for (let i = 0; i < model.length; ++i) {
            w = Math.max(w, rowMetrics.advanceWidth(textOf(model[i])) + 1,
                         detailMetrics.advanceWidth(detailOf(model[i])) + 1)
        }
        return w + 10 + 16 + 14 + 18 + (manageable ? 34 : 0)
    }
    FontMetrics { id: rowMetrics; font.family: Theme.fontFamily; font.pixelSize: Theme.fsControl; font.weight: Theme.weightSemibold }
    FontMetrics { id: detailMetrics; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }

    function disabledOf(m) {
        return (m && typeof m === "object" && m.disabled === true)
    }

    function openMenu() {
        if (!enabled || menu.opened)
            return
        highlighted = -1
        // An empty manageable list opens straight into the name field.
        adding = manageable && model.length === 0
        menu.open()
    }
    // Opens the list with the name field ready (guard actions, empty states).
    function openForAdding() {
        if (!enabled || !manageable)
            return
        if (!menu.opened)
            openMenu()
        adding = true
    }
    function submitNewName() {
        const name = addField.text.trim()
        if (name === "" || busy)
            return
        addField.text = ""
        addRequested(name)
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
        if (!manageable)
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

    onModelChanged: {
        if (_removingText === "")
            return
        for (let i = 0; i < model.length; ++i)
            if (textOf(model[i]) === _removingText)
                return
        _removingText = ""
        if (menu.opened) {
            removedGhost.y = _removingY
            listBurst.burstFrom(removedGhost)
        } else {
            fieldBurst.burstFrom(field)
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
            height: root.size === "sm" ? 30 : 36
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
                radius: height / 2
                visible: root.swatchOf(root.currentItem) !== ""
                color: root.swatchOf(root.currentItem) !== "" ? root.swatchOf(root.currentItem) : "transparent"
            }

            Text {
                id: valueText
                x: dot.visible ? dot.x + dot.width + 8 : 10
                width: (stampText.visible ? stampText.x : chevron.x) - x - 8
                anchors.verticalCenter: parent.verticalCenter
                elide: Text.ElideRight
                text: root.currentIndex >= 0 ? root.currentText : root.placeholderText
                color: root.currentIndex >= 0 ? Theme.textPrimary : Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsControl
            }

            // Short creation time of the chosen item, so same-named items stay apart.
            Text {
                id: stampText
                visible: root.currentIndex >= 0 && text !== "" && field.width >= 150
                x: chevron.x - width - 6
                anchors.verticalCenter: parent.verticalCenter
                text: root.stampOf(root.currentItem)
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
                font.features: { "tnum": 1 }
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
                        duration: Theme.move(Theme.motion.base)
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
                color: Theme.textSecondary
            }
        }
    }

    // B6 list popover, anchored under the field.
    Popover {
        id: menu
        parent: field
        align: root.menuAlign
        gap: 4
        width: Math.max(field.width, root.menuMinWidth,
                        Math.min(460, root.hasDetails ? Math.max(300, root._rowsWidth) : root._rowsWidth))
        onClosed: root.adding = false

        // One hover block behind the option rows, shared by mouse and keyboard (M7): it slides
        // from row to row and fades out only when the pointer leaves the list or the menu closes.
        MenuHighlight {
            objectName: "selectMenuHighlight"
            x: listColumn.x
            width: listColumn.width
            transform: Translate { y: listColumn.y }
            target: (menu.opened && root.highlighted >= 0 && root.highlighted < rowRepeater.count
                     && !root.disabledOf(root.model[root.highlighted]))
                    ? rowRepeater.itemAt(root.highlighted) : null
        }

        Column {
            id: listColumn
            width: parent.width
            // No gaps between rows: crossing a gap used to clear the highlight for a
            // moment and made the hover box flash from row to row.
            spacing: 0

            // The highlight clears only when the pointer leaves the whole list.
            HoverHandler {
                onHoveredChanged: if (!hovered) root.highlighted = -1
            }

            Repeater {
                id: rowRepeater
                model: root.model
                delegate: Rectangle {
                    id: row
                    required property var modelData
                    required property int index

                    readonly property bool isSelected: index === root.currentIndex
                    readonly property bool isDisabled: root.disabledOf(modelData)
                    readonly property string detail: root.detailOf(modelData)

                    width: parent.width
                    height: detail !== "" ? 44 : 32
                    radius: Theme.rSm
                    // The hover tint is the MenuHighlight block behind the rows (one source for
                    // mouse and keyboard: a HoverHandler keeps its hovered state across a popup
                    // close, which lit an untouched row on reopen). The selected row keeps its tint.
                    color: isSelected ? Theme.primarySubtle : "transparent"

                    MouseArea {
                        anchors.fill: parent
                        // Leave the minus button its own clicks.
                        anchors.rightMargin: removeButton.visible ? removeButton.width + 6 : 0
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
                        radius: height / 2
                        visible: root.swatchOf(row.modelData) !== ""
                        color: root.swatchOf(row.modelData) !== "" ? root.swatchOf(row.modelData) : "transparent"
                    }

                    Column {
                        x: rowDot.visible ? rowDot.x + 16 : 10
                        width: check.visible ? check.x - x - 8 : parent.width - x - 10
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 2

                        Text {
                            width: parent.width
                            elide: Text.ElideRight
                            text: root.textOf(row.modelData)
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsControl
                            font.weight: row.isSelected ? Theme.weightSemibold : Theme.weightRegular
                            color: row.isDisabled ? Theme.textDisabled : (row.isSelected ? Theme.primary : Theme.textPrimary)
                        }
                        Text {
                            visible: row.detail !== ""
                            width: parent.width
                            elide: Text.ElideRight
                            text: row.detail
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                            font.features: { "tnum": 1 }
                            color: Theme.textMuted
                        }
                    }

                    Icon {
                        id: check
                        visible: row.isSelected
                        x: (removeButton.visible ? removeButton.x - 4 : row.width - 10) - width
                        anchors.verticalCenter: parent.verticalCenter
                        name: "check"
                        size: 14
                        color: Theme.primary
                    }

                    InlineDeleteButton {
                        id: removeButton
                        visible: root.manageable
                        enabled: !root.busy
                        anchors.right: parent.right
                        anchors.rightMargin: 2
                        anchors.verticalCenter: parent.verticalCenter
                        icon: "minus"
                        tooltip: root.removeTooltip
                        onConfirmed: {
                            root._removingText = root.textOf(row.modelData)
                            root._removingY = row.y
                            root.removeRequested(row.index)
                        }
                    }
                    // Takes the clicks itself: the button's own TapHandler lets the
                    // release through to whatever lies under the popup.
                    MouseArea {
                        visible: removeButton.visible
                        enabled: removeButton.enabled
                        anchors.fill: removeButton
                        cursorShape: Qt.PointingHandCursor
                        onClicked: (mouse) => {
                            // While armed, the left 28 px hold the cancel x.
                            if (removeButton.armed && mouse.x < 28)
                                removeButton.disarm()
                            else
                                removeButton.activate()
                        }
                    }
                }
            }

            // "+ Add …" row; becomes a name field.
            Rectangle {
                visible: root.manageable && root.model.length > 0
                width: parent.width
                height: 1
                color: Theme.borderDefault
            }
            Item {
                visible: root.manageable
                width: parent.width
                height: root.adding ? addField.implicitHeight + 8 : 32

                MouseArea { anchors.fill: parent }  // clicks stay in the list

                Rectangle {
                    visible: !root.adding
                    anchors.fill: parent
                    radius: Theme.rSm
                    color: addHover.hovered && !root.busy ? Theme.bgHover : "transparent"
                    opacity: root.busy ? 0.45 : 1

                    Row {
                        x: 10
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 6
                        Icon {
                            anchors.verticalCenter: parent.verticalCenter
                            name: "plus"
                            size: 14
                            color: Theme.primary
                        }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: root.addLabel
                            color: Theme.primary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsControl
                            font.weight: Theme.weightSemibold
                        }
                    }
                    HoverHandler { id: addHover; cursorShape: Qt.PointingHandCursor }
                    TapHandler {
                        enabled: !root.busy
                        onTapped: root.adding = true
                    }
                }

                RowLayout {
                    visible: root.adding
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.leftMargin: 4
                    anchors.rightMargin: 2
                    spacing: 4
                    Input {
                        id: addField
                        Layout.fillWidth: true
                        enabled: !root.busy
                        placeholderText: root.addPlaceholder
                        onAccepted: root.submitNewName()
                    }
                    IconButton {
                        icon: "check"
                        size: 28
                        enabled: !root.busy && addField.text.trim() !== ""
                        tooltip: root.addLabel
                        onClicked: root.submitNewName()
                    }
                }
            }
        }

        // Where the removed row was, for its burst; sized like a row.
        Item {
            id: removedGhost
            width: listColumn.width
            height: 32
            visible: false
        }
        // Explicit size: filling the popover body would feed its childrenRect.
        DeleteBurst {
            id: listBurst
            width: listColumn.width
            height: listColumn.height
            count: 12
        }
    }

    // Particles for a removed row when the list is closed by then.
    DeleteBurst {
        id: fieldBurst
        x: field.x
        y: field.y
        width: field.width
        height: field.height
        count: 12
    }

    onAddingChanged: if (adding) Qt.callLater(addField.focusField)
}
