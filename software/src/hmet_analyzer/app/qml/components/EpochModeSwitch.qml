import QtQuick
import Theme

// Tab group for the Epoch pages: Frame Epoch, GPS Epoch and Review as one
// PillTabs group. Each Epoch page has its own copy in its own engine; the last
// shown tab is kept under "epochMode", so a page that becomes active starts at
// the previous page's tab and slides to its own.
// Controlled: it never sets currentIndex itself; the page sets it.
//   EpochModeSwitch { currentIndex: 0; active: vm.pageVisible; onActivated: (i) => ... }
// Indexes: 0 Frame Epoch, 1 GPS Epoch, 2 Review.
PillTabs {
    property bool gpsEnabled: true

    model: [qsTr("Frame Epoch"), qsTr("GPS Epoch"), qsTr("Review")]
    disabledIndexes: gpsEnabled ? [] : [1]
    memoKey: "epochMode"
}
