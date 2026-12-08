import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as QQC
import Theme

// Generic table over any QAbstractTableModel (e.g. table_model.SimpleTableModel).
// Header 36 px (bgSubtle, caption 600 secondary, click to sort), rows 40 px with hover and
// selection. When all columns fit, the last column fills the remaining width; when columns
// overflow horizontally, a sticky bottom horizontal scrollbar + step buttons let users pan.
Item {
    id: root

    property var model: null
    property var columnWidths: []          // px per column; the last column fills the rest
    property int sortColumn: -1
    property int sortOrder: Qt.AscendingOrder
    property int currentRow: -1
    property string emptyText: qsTr("No rows")
    // Columns drawn by cellComponent instead of plain text. The loaded item gets cellRow,
    // cellColumn and cellHovered, handles its own clicks, and these cells do not emit rowClicked.
    property var customColumns: []
    property Component cellComponent: null
    readonly property int headerHeight: 36
    readonly property int rowHeight: 40
    property int _hoverRow: -1
    // Bumped on the model's headerDataChanged so header bindings re-read (language switch).
    property int _headerRev: 0

    readonly property real _rawColumnsWidth: {
        const _cw = root.columnWidths
        const n = Math.max(0, tv.columns)
        let sum = 0
        for (let i = 0; i < n; i++) sum += _base(i)
        return sum
    }
    readonly property real _totalColumnsWidth: tv.columns > 0 ? Math.max(root.width, _rawColumnsWidth) : 0
    readonly property bool hasHorizontalOverflow: tv.columns > 0 && _rawColumnsWidth > root.width + 1
    readonly property int _footerHeight: hasHorizontalOverflow ? 34 : 0
    readonly property int _vScrollPad: vScroll.visible ? 14 : 0
    readonly property real _maxContentX: Math.max(0, _rawColumnsWidth - root.width)

    signal sortRequested(int column)
    signal rowClicked(int row)

    implicitWidth: 480
    implicitHeight: headerHeight + 4 * rowHeight

    function _base(c) {
        return (c < columnWidths.length && columnWidths[c] > 0) ? columnWidths[c] : 140
    }

    function _colWidth(c) {
        const n = tv.columns
        if (c < n - 1) return _base(c)
        var fixed = 0
        for (var i = 0; i < c; i++) fixed += _base(i)
        return Math.max(_base(c), root.width - fixed)
    }

    function _isNumeric(s) {
        return /^[-+]?[0-9][0-9.,]*%?$/.test(s)
    }

    function _sortBy(column) {
        if (sortColumn === column) {
            sortOrder = sortOrder === Qt.AscendingOrder ? Qt.DescendingOrder : Qt.AscendingOrder
        } else {
            sortColumn = column
            sortOrder = Qt.AscendingOrder
        }
        sortRequested(column)
    }

    function _scrollHorizontally(deltaPx) {
        const nextX = Math.max(0, Math.min(root._maxContentX, tv.contentX + Number(deltaPx)))
        tv.contentX = nextX
    }

    function _syncHScrollFromTable() {
        const total = Math.max(1, root._totalColumnsWidth)
        const maxPos = Math.max(0, 1.0 - hScroll.size)
        hScroll.position = Math.max(0, Math.min(maxPos, tv.contentX / total))
    }

    function _visibleColumnRangeText() {
        const n = Math.max(0, tv.columns)
        if (n <= 0) return ""
        const viewLeft = tv.contentX + 4
        const viewRight = tv.contentX + Math.max(1, tv.width) - 4
        let firstCol = -1
        let lastCol = -1
        let x = 0
        for (let i = 0; i < n; i++) {
            const w = _colWidth(i)
            if (x + w > viewLeft && x < viewRight) {
                if (firstCol < 0) firstCol = i + 1
                lastCol = i + 1
            }
            x += w
        }
        if (firstCol < 0) firstCol = 1
        if (lastCol < firstCol) lastCol = firstCol
        return qsTr("Cols %1–%2 / %3").arg(firstCol).arg(lastCol).arg(n)
    }

    // The first cell's text area of a row, in the table's own coordinates (a drawer title can
    // start from it, audit item M6). null when the row is not fully in view, vertically, or when
    // the first column is scrolled sideways.
    function rowTextRect(row) {
        if (row < 0 || row >= tv.rows || !tv.visible) return null
        const top = tv.y + row * root.rowHeight - tv.contentY
        if (top < tv.y - 0.5 || top + root.rowHeight > tv.y + tv.height + 0.5) return null
        if (tv.contentX > 0.5) return null
        return Qt.rect(Theme.sp3, top, Math.max(0, _colWidth(0) - 2 * Theme.sp3), root.rowHeight)
    }

    onWidthChanged: {
        tv.forceLayout()
        _syncHScrollFromTable()
    }
    onColumnWidthsChanged: {
        tv.forceLayout()
        _syncHScrollFromTable()
    }
    onModelChanged: {
        tv.contentX = 0
        tv.forceLayout()
        _syncHScrollFromTable()
    }

    // A hidden QQuickWidget does not polish, so apply data resets immediately.
    Connections {
        target: root.model
        ignoreUnknownSignals: true
        function onModelReset() {
            tv.contentX = 0
            tv.forceLayout()
            root._syncHScrollFromTable()
        }
        function onHeaderDataChanged() {
            root._headerRev += 1
        }
    }

    // Header row, scrolled horizontally with the body.
    Item {
        id: header
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        height: root.headerHeight
        clip: true

        Rectangle {
            anchors.fill: parent
            topLeftRadius: Theme.rSm
            topRightRadius: Theme.rSm
            color: Theme.bgSubtle
        }

        Row {
            id: headerRow
            x: -tv.contentX
            height: header.height

            Repeater {
                model: Math.max(0, tv.columns)
                delegate: Item {
                    id: headCell
                    required property int index
                    width: root._colWidth(index)
                    height: header.height

                    readonly property bool _active: root.sortColumn === index

                    Text {
                        anchors.left: parent.left
                        anchors.leftMargin: Theme.sp3
                        anchors.right: sortIcon.left
                        anchors.rightMargin: Theme.sp1
                        anchors.verticalCenter: parent.verticalCenter
                        // _headerRev makes the binding re-read the header when the model signals a change.
                        text: root._headerRev >= 0 && root.model ? root.model.headerData(headCell.index, Qt.Horizontal, Qt.DisplayRole) : ""
                        elide: Text.ElideRight
                        color: headCell._active ? Theme.textPrimary : Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsTableHeader
                        font.weight: Theme.weightSemibold
                    }

                    Icon {
                        id: sortIcon
                        anchors.right: parent.right
                        anchors.rightMargin: headCell.index === tv.columns - 1 ? Theme.sp3 + root._vScrollPad : Theme.sp3
                        anchors.verticalCenter: parent.verticalCenter
                        size: 14
                        name: !headCell._active ? "updown"
                              : root.sortOrder === Qt.AscendingOrder ? "chev-up" : "chev-down"
                        color: headCell._active ? Theme.primary : Theme.textMuted
                    }

                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        hoverEnabled: true
                        onClicked: root._sortBy(headCell.index)
                    }

                    Rectangle {
                        anchors.right: parent.right
                        anchors.top: parent.top
                        anchors.bottom: parent.bottom
                        width: 1
                        color: Theme.borderDefault
                        visible: headCell.index < tv.columns - 1
                    }
                }
            }
        }

        Rectangle {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            height: 1
            color: Theme.borderDefault
        }
    }

    TableView {
        id: tv
        visible: tv.rows > 0
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: header.bottom
        anchors.bottom: hFooter.top
        clip: true
        model: root.model
        columnSpacing: 0
        rowSpacing: 0
        boundsBehavior: Flickable.StopAtBounds
        columnWidthProvider: function (column) { return root._colWidth(column) }
        rowHeightProvider: function (row) { return root.rowHeight }

        onContentXChanged: {
            if (!hScroll.pressed)
                root._syncHScrollFromTable()
        }

        QQC.ScrollBar.vertical: QQC.ScrollBar {
            id: vScroll
            policy: QQC.ScrollBar.AsNeeded
            width: 10
            contentItem: Rectangle {
                implicitWidth: 6
                radius: width / 2
                color: vScroll.pressed ? Theme.textMuted : Theme.borderStrong
            }
        }

        WheelHandler {
            acceptedModifiers: Qt.ShiftModifier
            onWheel: (event) => {
                const delta = event.angleDelta.x !== 0 ? event.angleDelta.x : event.angleDelta.y
                root._scrollHorizontally(-delta * 0.6)
                event.accepted = true
            }
        }

        delegate: Rectangle {
            id: cell
            required property int row
            required property int column
            required property string display

            readonly property bool _selected: row === root.currentRow
            readonly property bool _numeric: root._isNumeric(display)
            readonly property bool _custom: root.cellComponent !== null && root.customColumns.indexOf(column) >= 0

            color: _selected ? Theme.primarySubtle
                 : (row === root._hoverRow ? Theme.bgHover : (row % 2 === 1 ? Theme.bgCanvas : Theme.bgSurface))

            Loader {
                anchors.fill: parent
                anchors.rightMargin: cell.column === tv.columns - 1 ? root._vScrollPad : 0
                active: cell._custom
                sourceComponent: root.cellComponent
                onLoaded: {
                    item.cellRow = Qt.binding(() => cell.row)
                    item.cellColumn = Qt.binding(() => cell.column)
                    item.cellHovered = Qt.binding(() => cell.row === root._hoverRow)
                }
            }

            Text {
                visible: !cell._custom
                anchors.fill: parent
                anchors.leftMargin: Theme.sp3
                anchors.rightMargin: cell.column === tv.columns - 1 ? Theme.sp3 + root._vScrollPad : Theme.sp3
                verticalAlignment: Text.AlignVCenter
                horizontalAlignment: cell._numeric ? Text.AlignRight : Text.AlignLeft
                text: cell.display
                elide: Text.ElideRight
                color: cell.column === 0 ? Theme.textPrimary : Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsTableCell
                font.weight: cell.column === 0 ? Theme.weightSemibold : Theme.weightRegular
                font.features: { "tnum": 1 }
            }

            // Second cue for the selected row: its tint is close to the hover tint.
            Rectangle {
                visible: cell._selected && cell.column === 0
                anchors.left: parent.left
                anchors.top: parent.top
                anchors.bottom: parent.bottom
                width: 2
                color: Theme.primary
            }

            Rectangle {
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.bottom: parent.bottom
                width: 1
                color: Theme.bgSubtle
                visible: root.hasHorizontalOverflow && cell.column < tv.columns - 1
            }

            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 1
                color: Theme.borderDefault
            }

            HoverHandler {
                onHoveredChanged: {
                    if (hovered) root._hoverRow = cell.row
                    else if (root._hoverRow === cell.row) root._hoverRow = -1
                }
            }

            TapHandler {
                enabled: !cell._custom
                onTapped: {
                    root.currentRow = cell.row
                    root.rowClicked(cell.row)
                }
            }
        }
    }

    // Bottom Horizontal Scrollbar & Column Navigation Strip (shown only when wider than viewport)
    Rectangle {
        id: hFooter
        visible: root.hasHorizontalOverflow
        height: root._footerHeight
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        color: Theme.bgCanvas

        Rectangle {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            height: 1
            color: Theme.borderDefault
        }

        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: Theme.sp2
            anchors.rightMargin: Theme.sp3
            spacing: Theme.sp2

            Rectangle {
                width: 24
                height: 22
                radius: Theme.rXs
                color: leftStepMouse.containsMouse && tv.contentX > 1 ? Theme.bgHover : Theme.bgSurface
                border.width: 1
                border.color: Theme.borderStrong
                opacity: tv.contentX > 1 ? 1.0 : 0.45

                Text {
                    anchors.centerIn: parent
                    text: "‹"
                    color: Theme.textPrimary
                    font.pixelSize: 14
                    font.weight: Font.Bold
                }
                MouseArea {
                    id: leftStepMouse
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: tv.contentX > 1 ? Qt.PointingHandCursor : Qt.ArrowCursor
                    onClicked: root._scrollHorizontally(-220)
                }
            }

            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 22

                QQC.ScrollBar {
                    id: hScroll
                    anchors.fill: parent
                    orientation: Qt.Horizontal
                    policy: QQC.ScrollBar.AlwaysOn
                    size: root._totalColumnsWidth > 0 ? Math.min(1.0, root.width / root._totalColumnsWidth) : 1.0

                    onPositionChanged: {
                        if (pressed && root._totalColumnsWidth > 0) {
                            const nextX = Math.max(0, Math.min(root._maxContentX, position * root._totalColumnsWidth))
                            if (Math.abs(tv.contentX - nextX) > 0.5)
                                tv.contentX = nextX
                        }
                    }

                    background: Rectangle {
                        anchors.verticalCenter: parent.verticalCenter
                        width: parent.width
                        height: 10
                        radius: height / 2
                        color: Theme.borderDefault
                    }
                    contentItem: Rectangle {
                        implicitHeight: 10
                        radius: height / 2
                        color: hScroll.pressed ? Theme.primary : (hScroll.hovered ? Theme.textSecondary : Theme.textMuted)
                    }
                }
            }

            Rectangle {
                width: 24
                height: 22
                radius: Theme.rXs
                color: rightStepMouse.containsMouse && tv.contentX < root._maxContentX - 1 ? Theme.bgHover : Theme.bgSurface
                border.width: 1
                border.color: Theme.borderStrong
                opacity: tv.contentX < root._maxContentX - 1 ? 1.0 : 0.45

                Text {
                    anchors.centerIn: parent
                    text: "›"
                    color: Theme.textPrimary
                    font.pixelSize: 14
                    font.weight: Font.Bold
                }
                MouseArea {
                    id: rightStepMouse
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: tv.contentX < root._maxContentX - 1 ? Qt.PointingHandCursor : Qt.ArrowCursor
                    onClicked: root._scrollHorizontally(220)
                }
            }

            Rectangle {
                height: 22
                width: colRangeTxt.implicitWidth + 14
                radius: Theme.rXs
                color: Theme.bgSurface
                border.width: 1
                border.color: Theme.borderDefault

                Text {
                    id: colRangeTxt
                    anchors.centerIn: parent
                    text: root._visibleColumnRangeText() + qsTr(" · Drag or Shift+Wheel")
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsMicro
                    font.weight: Theme.weightMedium
                }
            }
        }
    }

    // Empty state (rowCount 0).
    Item {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: header.bottom
        anchors.bottom: hFooter.top
        visible: tv.rows === 0 && root.emptyText !== ""

        Column {
            anchors.centerIn: parent
            spacing: Theme.sp2

            Icon {
                anchors.horizontalCenter: parent.horizontalCenter
                name: "search"
                size: 18
                color: Theme.textMuted
            }
            Text {
                id: emptyLabel
                anchors.horizontalCenter: parent.horizontalCenter
                text: root.emptyText
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsLabel
            }
        }
    }
}
