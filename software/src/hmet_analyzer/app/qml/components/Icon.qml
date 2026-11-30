import QtQuick
import Theme

// Outline icon from app/qml/icons/<name>.svg, recoloured by the "icon" image provider.
Image {
    id: root
    property string name: ""
    property color color: Theme.textSecondary
    property int size: 18

    width: size
    height: size
    visible: name !== ""
    sourceSize: Qt.size(Math.ceil(size * Screen.devicePixelRatio), Math.ceil(size * Screen.devicePixelRatio))
    source: name === "" ? "" : "image://icon/" + name + "?color=" + encodeURIComponent(color.toString())
    fillMode: Image.PreserveAspectFit
    smooth: true
    cache: true
}
