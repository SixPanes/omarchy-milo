import QtQuick
import QtQuick.Layouts
import Quickshell
import Quickshell.Hyprland
import Quickshell.Io
import Quickshell.Wayland

ShellRoot {
  id: root

  property string daemonUrl: "http://127.0.0.1:41110"
  readonly property string xdgRuntimeDir: Quickshell.env("XDG_RUNTIME_DIR") || ""
  readonly property string eventsSockPath: xdgRuntimeDir ? (xdgRuntimeDir + "/milo/events.sock") : "/tmp/milo-events.sock"
  readonly property string tokenFilePath: xdgRuntimeDir ? (xdgRuntimeDir + "/milo/token") : ""
  readonly property string homeDir: Quickshell.env("HOME") || ""
  readonly property string themeCfgPath: homeDir ? (homeDir + "/.config/omarchy/current/theme/colors.toml") : ""
  readonly property string themeStatePath: homeDir ? (homeDir + "/.local/state/omarchy/current/theme/colors.toml") : ""
  readonly property string themeNamePath: homeDir ? (homeDir + "/.local/state/omarchy/current/theme-name") : ""
  readonly property var themePalette: parseThemeColors(themeCfgFile.text() || themeStateFile.text() || "")

  FileView {
    id: themeCfgFile
    path: root.themeCfgPath
    blockLoading: true
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
  }

  FileView {
    id: themeStateFile
    path: root.themeStatePath
    blockLoading: true
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
  }

  FileView {
    id: themeNameFile
    path: root.themeNamePath
    blockLoading: true
    watchChanges: true
    printErrors: false
    onFileChanged: {
      reload();
      themeCfgFile.reload();
      themeStateFile.reload();
    }
  }

  Timer {
    interval: 3000
    repeat: true
    running: true
    onTriggered: {
      themeCfgFile.reload();
      themeStateFile.reload();
    }
  }

  function parseThemeColors(raw) {
    var pal = {
      isLight: false,
      bg: "#141A23",
      bgDeep: "#0E1722",
      bgCard: "#11161E",
      bgElevated: "#242B38",
      fg: "#F3F4F6",
      fgMuted: "#9CA3AF",
      fgSub: "#CBD5E1",
      accent: "#38BDF8",
      orange: "#F97316",
      cyan: "#38BDF8"
    };
    var txt = String(raw || "");
    if (!txt) return pal;
    var lines = txt.split(/\r?\n/);
    var kv = {};
    for (var i = 0; i < lines.length; i++) {
      var m = lines[i].match(/^\s*([a-zA-Z0-9_]+)\s*=\s*"([^"]+)"/);
      if (m) kv[m[1]] = m[2];
    }
    if (kv.mode === "light") pal.isLight = true;
    if (kv.background) pal.bg = kv.background;
    if (kv.darker_background || kv.dark_background) pal.bgDeep = kv.darker_background || kv.dark_background;
    if (kv.dark_background || kv.background) pal.bgCard = kv.dark_background || kv.background;
    if (kv.lighter_background || kv.selection) pal.bgElevated = kv.lighter_background || kv.selection;
    if (kv.bright_foreground || kv.foreground) pal.fg = kv.bright_foreground || kv.foreground;
    if (kv.dark_foreground || kv.muted) pal.fgMuted = kv.dark_foreground || kv.muted;
    if (kv.light_foreground || kv.foreground) pal.fgSub = kv.light_foreground || kv.foreground;
    if (kv.accent) pal.accent = kv.accent;
    if (kv.orange) pal.orange = kv.orange;
    if (kv.cyan || kv.accent) pal.cyan = kv.cyan || kv.accent;
    return pal;
  }

  function withAlpha(hexColor, alpha) {
    var c = Qt.color(String(hexColor));
    return Qt.rgba(c.r, c.g, c.b, alpha);
  }

  property var cards: []
  property bool hudInteractive: false
  property var highlightBox: null
  readonly property bool hasWideCard: {
    for (var i = 0; i < cards.length; i++) {
      var c = cards[i];
      if (c && (c.id === "milo-help" || c.kind === "html")) return true;
    }
    return false;
  }

  FileView {
    id: tokenFile
    path: root.tokenFilePath
    blockLoading: true
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
  }

  function bearerToken() {
    if (!root.tokenFilePath) return "";
    return String(tokenFile.text() || "").trim();
  }

  function postAction(path, body) {
    var xhr = new XMLHttpRequest();
    xhr.open("POST", root.daemonUrl + path);
    xhr.setRequestHeader("Content-Type", "application/json");
    var tok = root.bearerToken();
    if (tok) xhr.setRequestHeader("Authorization", "Bearer " + tok);
    xhr.send(JSON.stringify(body || {}));
  }

  function openExternalUrl(url) {
    if (!url) return;
    linkOpener.command = ["xdg-open", String(url)];
    linkOpener.running = true;
  }

  Process {
    id: linkOpener
    command: ["true"]
    running: false
  }

  Socket {
    id: eventSock
    path: root.eventsSockPath
    connected: true
    parser: SplitParser {
      onRead: function(line) {
        var s = String(line).trim();
        if (!s) return;
        try {
          var ev = JSON.parse(s);
          if (ev.type === "hud_state") {
            root.cards = ev.cards || [];
            root.hudInteractive = !!ev.hud_interactive;
            if (ev.highlight !== undefined) root.highlightBox = ev.highlight;
          } else if (ev.type === "state") {
            if (ev.hud_interactive !== undefined) root.hudInteractive = !!ev.hud_interactive;
          } else if (ev.type === "highlight") {
            root.highlightBox = ev.box || null;
          }
        } catch (e) {}
      }
    }
    onConnectionStateChanged: {
      if (connected) {
        tokenFile.reload();
      } else {
        root.highlightBox = null;
      }
    }
  }

  Timer {
    id: reconnectTimer
    interval: 1000
    repeat: true
    running: !eventSock.connected
    onTriggered: {
      eventSock.connected = false;
      eventSock.connected = true;
    }
  }

  Variants {
    model: Quickshell.screens

    PanelWindow {
      id: hudWin
      required property var modelData
      screen: modelData
      color: "transparent"

      readonly property bool isFocusedScreen: !Hyprland.focusedMonitor || (screen && screen.name === Hyprland.focusedMonitor.name)
      readonly property bool hasCardsHere: isFocusedScreen && root.cards.length > 0
      readonly property bool boxOnScreen: {
        if (!root.highlightBox || !screen) return false;
        var b = root.highlightBox;
        return (b.x + b.w > screen.x) && (b.x < screen.x + screen.width) && (b.y + b.h > screen.y) && (b.y < screen.y + screen.height);
      }

      visible: hasCardsHere || boxOnScreen

      anchors {
        top: true
        bottom: true
        left: true
        right: true
      }

      WlrLayershell.namespace: "milo-hud"
      WlrLayershell.layer: WlrLayer.Overlay
      WlrLayershell.keyboardFocus: WlrKeyboardFocus.None

      // CLICK-THROUGH BY DEFAULT: empty Region when hudInteractive is false
      mask: Region {
        item: (root.hudInteractive && hasCardsHere) ? cardsLayer : null
      }

      // 1. Target highlight bounding box (always click-through)
      Rectangle {
        visible: boxOnScreen
        x: root.highlightBox ? (root.highlightBox.x - screen.x) : 0
        y: root.highlightBox ? (root.highlightBox.y - screen.y) : 0
        width: root.highlightBox ? root.highlightBox.w : 0
        height: root.highlightBox ? root.highlightBox.h : 0
        color: root.withAlpha(root.themePalette.orange, 0.10)
        radius: 10
        border.width: 3
        border.color: root.themePalette.orange

        Rectangle {
          anchors.left: parent.left
          anchors.bottom: parent.top
          anchors.bottomMargin: 6
          width: labelText.implicitWidth + 18
          height: 24
          radius: 12
          color: root.withAlpha(root.themePalette.bg, 0.92)
          border.width: 1
          border.color: root.themePalette.orange

          Text {
            id: labelText
            anchors.centerIn: parent
            text: root.highlightBox ? (root.highlightBox.label || "Target") : ""
            color: root.themePalette.orange
            font.pixelSize: 11
            font.bold: true
          }
        }
      }

      // 2. Structured HUD cards stack (responsive width + bounded scrollable container)
      Item {
        id: cardsLayer
        visible: hasCardsHere
        anchors.top: parent.top
        anchors.right: parent.right
        anchors.topMargin: 44
        anchors.rightMargin: 20
        width: Math.min(root.hasWideCard ? 460 : 360, Math.max(280, hudWin.width - 40))
        height: cardsFlick.height

        Flickable {
          id: cardsFlick
          width: parent.width
          height: Math.min(cardsCol.implicitHeight, Math.max(200, hudWin.height - 64))
          contentWidth: width
          contentHeight: cardsCol.implicitHeight
          clip: true
          boundsBehavior: Flickable.StopAtBounds

          Column {
            id: cardsCol
            width: parent.width
            spacing: 10

          // Interactive mode helper bar
          Rectangle {
            visible: root.hudInteractive
            width: parent.width
            height: 28
            radius: 14
            color: root.withAlpha(root.themePalette.bgDeep, 0.90)
            border.width: 1
            border.color: root.withAlpha(root.themePalette.accent, 0.45)

            RowLayout {
              anchors.fill: parent
              anchors.leftMargin: 12
              anchors.rightMargin: 8
              Text {
                Layout.fillWidth: true
                text: "HUD Interactive — click links or dismiss"
                color: root.themePalette.accent
                font.pixelSize: 11
              }
              Text {
                text: "Done"
                color: root.themePalette.accent
                font.pixelSize: 11
                font.bold: true
                MouseArea {
                  anchors.fill: parent
                  cursorShape: Qt.PointingHandCursor
                  onClicked: root.postAction("/prefs", { hud_interactive: false })
                }
              }
            }
          }

          Repeater {
            model: root.cards

            Rectangle {
              required property var modelData
              width: cardsCol.width
              implicitHeight: cardInner.implicitHeight + 22
              height: implicitHeight
              radius: 14
              color: root.withAlpha(root.themePalette.bgCard, 0.91)
              border.width: 1
              border.color: root.hudInteractive ? root.withAlpha(root.themePalette.accent, 0.5) : root.withAlpha(root.themePalette.fg, 0.20)

              ColumnLayout {
                id: cardInner
                anchors.fill: parent
                anchors.margins: 11
                spacing: 6

                RowLayout {
                  Layout.fillWidth: true
                  spacing: 6

                  Text {
                    Layout.fillWidth: true
                    text: modelData.title || "Note"
                    color: root.themePalette.fg
                    font.pixelSize: 13
                    font.bold: true
                    elide: Text.ElideRight
                  }

                  Text {
                    visible: root.hudInteractive
                    text: "✕"
                    color: root.themePalette.fgMuted
                    font.pixelSize: 12
                    MouseArea {
                      anchors.fill: parent
                      cursorShape: Qt.PointingHandCursor
                      onClicked: root.postAction("/hud/dismiss", { id: modelData.id })
                    }
                  }
                }

                // Plain text card body
                Text {
                  visible: modelData.kind === "card" && (modelData.body || "").length > 0
                  Layout.fillWidth: true
                  text: modelData.body || ""
                  color: root.themePalette.fgSub
                  font.pixelSize: 12
                  wrapMode: Text.Wrap
                }

                // RichText HTML subset card
                Text {
                  visible: modelData.kind === "html" && (modelData.html || "").length > 0
                  Layout.fillWidth: true
                  textFormat: Text.RichText
                  text: modelData.html || ""
                  color: root.themePalette.fgSub
                  font.pixelSize: 12
                  wrapMode: Text.Wrap
                  onLinkActivated: function(link) {
                    if (root.hudInteractive) root.openExternalUrl(link);
                  }
                }

                // Clickable link card (file:/// or https://)
                ColumnLayout {
                  visible: modelData.kind === "link"
                  Layout.fillWidth: true
                  spacing: 3

                  Text {
                    visible: (modelData.desc || "").length > 0
                    Layout.fillWidth: true
                    text: modelData.desc || ""
                    color: root.themePalette.fgMuted
                    font.pixelSize: 12
                    wrapMode: Text.Wrap
                  }

                  Text {
                    Layout.fillWidth: true
                    text: modelData.url || ""
                    color: root.themePalette.accent
                    font.pixelSize: 11
                    font.underline: true
                    elide: Text.ElideMiddle
                    MouseArea {
                      anchors.fill: parent
                      enabled: root.hudInteractive
                      cursorShape: root.hudInteractive ? Qt.PointingHandCursor : Qt.ArrowCursor
                      onClicked: root.openExternalUrl(modelData.url)
                    }
                  }
                }
              }
            }
          }
          }
        }
      }
    }
  }
}
