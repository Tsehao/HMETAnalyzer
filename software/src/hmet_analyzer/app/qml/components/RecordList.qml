import QtQuick
import QtQuick.Controls.Basic as QQC
import Theme

// Workbench records list (mockup .records). model: array of {name, line, status}; status is a
// StatusDot state. Search filters by name. Click selects (currentIndex) and emits activated(index).
// multiSelect adds a checkbox per row; checkedIndexes holds the checked model indexes.
// compactNames shows long names as first 4 + … + last 4; hover shows the full name.
Item {
    id: root

    property var model: []
    property int currentIndex: -1
    property bool multiSelect: false
    property bool compactNames: true
    property var checkedIndexes: []
    property alias searchText: input.text
    property string searchPlaceholder: qsTr("Search recordings")

    signal activated(int index)
    signal checkedChanged()

    property var _rows: []
    readonly property int _total: model ? model.length : 0
    // Geometry for page-level guidance pointing at the checkbox column.
    readonly property real checkColumnX: Theme.sp2 + 3
    readonly property real checkColumnWidth: 26
    readonly property real rowsY: list.y
    readonly property real rowsHeight: Math.min(list.contentHeight, list.height)

    implicitWidth: Theme.recordsW
    implicitHeight: 320

    function displayName(name) {
        const full = String(name === undefined || name === null ? "" : name)
        if (!compactNames || full.length <= 9)
            return full
        return full.slice(0, 4) + "…" + full.slice(-4)
    }

    function _rebuild() {
        const q = input.text.trim().toLowerCase()
        const out = []
        const src = root.model || []
        for (let i = 0; i < src.length; i++) {
            if (q === "" || String(src[i].name).toLowerCase().indexOf(q) >= 0)
                out.push({ idx: i, rec: src[i] })
        }
        root._rows = out
    }

    function _toggle(idx) {
        const a = checkedIndexes.slice()
        const p = a.indexOf(idx)
        if (p >= 0) a.splice(p, 1)
        else a.push(idx)
        a.sort((x, y) => x - y)
        checkedIndexes = a
        checkedChanged()
    }

    function _select(idx) {
        // Let a bound view-model update the index first; assigning here would
        // permanently break `currentIndex: vm.selectedIndex`.
        activated(idx)
        if (currentIndex !== idx)
            currentIndex = idx
    }

    function _revealCurrent() {
        for (let i = 0; i < _rows.length; i++) {
            if (_rows[i].idx === currentIndex) {
                list.positionViewAtIndex(i, ListView.Contain)
                return
            }
        }
    }

    onCurrentIndexChanged: Qt.callLater(_revealCurrent)
    onModelChanged: _rebuild()
    Component.onCompleted: _rebuild()

    // Search field.
    Rectangle {
        id: searchBox
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: Theme.sp3
        height: 32
        radius: Theme.rMd
        color: Theme.bgSubtle
        border.width: 1
        border.color: "transparent"

        Icon {
            id: searchIcon
            anchors.left: parent.left
            anchors.leftMargin: Theme.sp2 + 2
            anchors.verticalCenter: parent.verticalCenter
            name: "search"
            size: 14
            color: Theme.textMuted
        }

        TextInput {
            id: input
            anchors.left: searchIcon.right
            anchors.right: parent.right
            anchors.leftMargin: Theme.sp2
            anchors.rightMargin: Theme.sp2
            anchors.verticalCenter: parent.verticalCenter
            color: Theme.textPrimary
            selectionColor: Theme.primaryBorder
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsControl
            clip: true
            selectByMouse: true
            activeFocusOnTab: true
            onTextChanged: root._rebuild()

            Text {
                anchors.verticalCenter: parent.verticalCenter
                visible: input.text === "" && !input.activeFocus
                text: root.searchPlaceholder
                color: Theme.textMuted
                font: input.font
            }
        }
    }

    FocusRing {
        target: searchBox
        shown: input.activeFocus
        targetRadius: Theme.rMd
    }

    // Footer.
    Rectangle {
        id: foot
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: 32
        color: "transparent"

        Rectangle {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            height: 1
            color: Theme.borderDefault
        }

        Text {
            anchors.left: parent.left
            anchors.leftMargin: Theme.sp3
            anchors.verticalCenter: parent.verticalCenter
            text: qsTr("%1 / %2").arg(root.currentIndex >= 0 ? root.currentIndex + 1 : 0).arg(root._total)
            color: Theme.textMuted
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
            font.features: { "tnum": 1 }
        }

        // Batch scope shortcuts for lists with checkboxes.
        Row {
            visible: root.multiSelect
            anchors.right: parent.right
            anchors.rightMargin: Theme.sp3
            anchors.verticalCenter: parent.verticalCenter
            spacing: Theme.sp3

            Repeater {
                model: [
                    { label: qsTr("All"), all: true },
                    { label: qsTr("Clear"), all: false }
                ]
                delegate: Text {
                    required property var modelData
                    text: modelData.label
                    color: footHover.hovered ? Theme.primaryHover : Theme.primary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                    font.weight: Font.DemiBold
                    HoverHandler { id: footHover; cursorShape: Qt.PointingHandCursor }
                    TapHandler {
                        onTapped: {
                            root.checkedIndexes = modelData.all ? root._rows.map(r => r.idx) : []
                            root.checkedChanged()
                        }
                    }
                }
            }
        }
    }

    ListView {
        id: list
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: searchBox.bottom
        anchors.bottom: foot.top
        anchors.leftMargin: Theme.sp2
        anchors.rightMargin: Theme.sp2
        anchors.topMargin: Theme.sp1
        anchors.bottomMargin: Theme.sp1
        clip: true
        spacing: 2
        activeFocusOnTab: true
        model: root._rows
        boundsBehavior: Flickable.StopAtBounds

        Keys.onUpPressed: {
            const pos = root._rows.findIndex(r => r.idx === root.currentIndex)
            for (let i = pos - 1; i >= 0; --i) {
                if (!Boolean(root._rows[i].rec.disabled)) {
                    root._select(root._rows[i].idx)
                    return
                }
            }
        }
        Keys.onDownPressed: {
            const pos = root._rows.findIndex(r => r.idx === root.currentIndex)
            for (let i = pos + 1; i < root._rows.length; ++i) {
                if (!Boolean(root._rows[i].rec.disabled)) {
                    root._select(root._rows[i].idx)
                    return
                }
            }
        }
        Keys.onReturnPressed: if (root.currentIndex >= 0) root.activated(root.currentIndex)

        delegate: Rectangle {
            id: rowItem
            required property var modelData
            required property int index

            readonly property int idx: modelData.idx
            readonly property bool rowDisabled: Boolean(modelData.rec.disabled)
            readonly property bool selected: idx === root.currentIndex
            readonly property bool checked: root.checkedIndexes.indexOf(idx) >= 0
            readonly property bool hot: rowHover.hovered

            width: list.width
            height: meta.implicitHeight + 2 * 10
            radius: Theme.rMd
            opacity: rowDisabled ? 0.45 : 1.0
            color: selected ? Theme.primarySubtle : (!rowDisabled && hot ? Theme.bgHover : "transparent")
            border.width: 1
            border.color: selected ? Theme.primaryBorder : "transparent"

            QQC.ToolTip.visible: hot && (
                root.displayName(modelData.rec.name) !== String(modelData.rec.name)
                || Boolean(modelData.rec.detail)
                || lineText.truncated
            )
            QQC.ToolTip.text: {
                const fullName = String(modelData.rec.name || "")
                const info = String(modelData.rec.detail || modelData.rec.line || "")
                return info !== "" ? (fullName + "\n" + info) : fullName
            }
            QQC.ToolTip.delay: 400

            Item {
                id: rowContent
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                anchors.leftMargin: Theme.sp2
                anchors.rightMargin: Theme.sp2
                height: meta.implicitHeight

                // Multi-select checkbox (16 px, primary when checked).
                Rectangle {
                    id: checkBox
                    visible: root.multiSelect
                    anchors.left: parent.left
                    anchors.verticalCenter: parent.verticalCenter
                    width: 16
                    height: 16
                    radius: 4
                    border.width: 1.5
                    border.color: rowItem.checked ? Theme.primary : Theme.borderStrong
                    color: rowItem.checked ? Theme.primary : Theme.bgSurface
                    Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

                    CheckMark {
                        anchors.centerIn: parent
                        width: 10
                        height: 10
                        lineWidth: 2
                        color: Theme.textOnPrimary
                        drawn: rowItem.checked
                        animated: false
                    }

                    TapHandler {
                        onTapped: root._toggle(rowItem.idx)
                    }
                }

                StatusDot {
                    id: dot
                    anchors.left: root.multiSelect ? checkBox.right : rowContent.left
                    anchors.leftMargin: root.multiSelect ? Theme.sp2 : 0
                    anchors.verticalCenter: parent.verticalCenter
                    status: rowItem.modelData.rec.status || "none"
                }

                Column {
                    id: meta
                    anchors.left: dot.right
                    anchors.leftMargin: Theme.sp2
                    anchors.right: rowContent.right
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 2

                    Text {
                        width: parent.width
                        text: root.displayName(rowItem.modelData.rec.name)
                        elide: Text.ElideRight
                        color: rowItem.selected ? Theme.primary : Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsControl
                        font.weight: Theme.weightSemibold
                    }
                    Text {
                        id: lineText
                        width: parent.width
                        text: rowItem.modelData.rec.line || ""
                        elide: Text.ElideRight
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                }
            }

            HoverHandler {
                id: rowHover
                cursorShape: rowItem.rowDisabled ? Qt.ArrowCursor : Qt.PointingHandCursor
            }

            TapHandler {
                enabled: !rowItem.rowDisabled
                onTapped: {
                    input.forceActiveFocus()
                    root._select(rowItem.idx)
                    list.forceActiveFocus()
                }
            }
        }
    }
}
