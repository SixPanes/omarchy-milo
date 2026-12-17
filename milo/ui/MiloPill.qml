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
      red: "#EF4444",
      yellow: "#FBBF24",
      orange: "#F97316",
      green: "#34D399",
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
    if (kv.red) pal.red = kv.red;
    if (kv.yellow) pal.yellow = kv.yellow;
    if (kv.orange) pal.orange = kv.orange;
    if (kv.green) pal.green = kv.green;
    if (kv.cyan || kv.accent) pal.cyan = kv.cyan || kv.accent;
    return pal;
  }

  function withAlpha(hexColor, alpha) {
    var c = Qt.color(String(hexColor));
    return Qt.rgba(c.r, c.g, c.b, alpha);
  }

  property string agentState: "idle"
  property bool pillVisible: false
  property bool computerUse: false
  property bool audioEnabled: true
  property bool hudInteractive: false
  property int hudCardsCount: 0
  property bool aecActive: false
  property string currentModel: ""
  property string liveTranscript: ""
  property bool transcriptFinal: false
  property string lastReply: ""
  property string lastError: ""
  property real micLevel: 0.0
  property var pendingConfirm: null
  property var pendingChoice: null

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

  function fetchStatus() {
    var xhr = new XMLHttpRequest();
    xhr.open("GET", root.daemonUrl + "/status");
    xhr.onreadystatechange = function() {
      if (xhr.readyState === XMLHttpRequest.DONE && xhr.status === 200) {
        try {
          var st = JSON.parse(xhr.responseText);
          st.type = "state";
          root.handleEvent(st);
        } catch (e) {}
      }
    };
    xhr.send();
  }

  function handleEvent(ev) {
    if (!ev || !ev.type) return;
    if (ev.type === "state") {
      root.agentState = ev.state || "idle";
      root.pillVisible = !!ev.pill_visible;
      root.computerUse = !!ev.computer_use;
      if (ev.audio_enabled !== undefined) root.audioEnabled = !!ev.audio_enabled;
      if (ev.hud_interactive !== undefined) root.hudInteractive = !!ev.hud_interactive;
      if (ev.hud_cards_count !== undefined) root.hudCardsCount = ev.hud_cards_count || 0;
      if (ev.aec_active !== undefined) root.aecActive = !!ev.aec_active;
      if (ev.current_model !== undefined) root.currentModel = ev.current_model || "";
      if (ev.last_user_text !== undefined) root.liveTranscript = ev.last_user_text;
      if (ev.last_reply !== undefined) root.lastReply = ev.last_reply;
      if (ev.last_error !== undefined) root.lastError = ev.last_error;
      if (ev.mic_level !== undefined) root.micLevel = ev.mic_level;
      root.pendingConfirm = ev.pending_confirm || null;
      root.pendingChoice = ev.pending_choice || null;
    } else if (ev.type === "level") {
      root.micLevel = ev.mic_level || 0.0;
    } else if (ev.type === "transcript") {
      root.liveTranscript = ev.text || "";
      root.transcriptFinal = !!ev.final;
    } else if (ev.type === "reply_delta") {
      root.lastReply = ev.text || "";
    } else if (ev.type === "confirm_request") {
      root.pendingConfirm = ev;
    } else if (ev.type === "choice_request") {
      root.pendingChoice = ev;
    } else if (ev.type === "error") {
      root.lastError = ev.message || "Error";
    }
  }

  function dismissLocalAndAbort() {
    root.pillVisible = false;
    root.agentState = "idle";
    root.pendingConfirm = null;
    root.pendingChoice = null;
    root.postAction("/abort", { hide: true });
  }

  function handleEscape() {
    // Safety invariant: if daemon socket is disconnected, ALWAYS hide immediately on 1st Esc
    if (!eventSock.connected) {
      root.pillVisible = false;
      root.agentState = "idle";
      root.pendingConfirm = null;
      root.pendingChoice = null;
      return;
    }
    if (root.agentState === "confirm") {
      root.postAction("/confirm", { approved: false });
      return;
    }
    if (root.agentState === "speaking" || root.agentState === "thinking" || root.agentState === "acting") {
      root.agentState = "listening";
      root.postAction("/interrupt");
      return;
    }
    root.dismissLocalAndAbort();
  }

  Component.onCompleted: fetchStatus()

  Socket {
    id: eventSock
    path: root.eventsSockPath
    connected: true
    parser: SplitParser {
      onRead: function(line) {
        var s = String(line).trim();
        if (!s) return;
        try {
          root.handleEvent(JSON.parse(s));
        } catch (e) {}
      }
    }
    onConnectionStateChanged: {
      if (connected) {
        tokenFile.reload();
      } else {
        root.pillVisible = false;
        root.agentState = "idle";
        root.pendingConfirm = null;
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
      id: win
      required property var modelData
      screen: modelData

      readonly property bool isFocusedScreen: !Hyprland.focusedMonitor || (screen && screen.name === Hyprland.focusedMonitor.name)
      visible: root.pillVisible && isFocusedScreen
      color: "transparent"

      anchors {
        bottom: true
        left: true
        right: true
      }
      margins.bottom: 42
      implicitHeight: Math.max(72, mainCol.implicitHeight + 16)

      WlrLayershell.namespace: "milo-pill"
      WlrLayershell.layer: WlrLayer.Overlay
      WlrLayershell.keyboardFocus: (visible && root.agentState !== "acting") ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None

      mask: Region {
        item: visible ? mainCol : null
      }

      onVisibleChanged: {
        if (visible) {
          inputField.forceActiveFocus();
        }
      }

      Item {
        anchors.fill: parent

        Column {
          id: mainCol
          anchors.horizontalCenter: parent.horizontalCenter
          anchors.bottom: parent.bottom
          anchors.bottomMargin: 8
          spacing: 8

          // Confirmation & phonetic "Did you mean?" choice card
          Rectangle {
            id: confirmCard
            readonly property bool isChoice: root.pendingChoice !== null
            readonly property var choiceOpts: (root.pendingChoice && root.pendingChoice.options) ? root.pendingChoice.options : []
            visible: root.agentState === "confirm" && (root.pendingConfirm !== null || root.pendingChoice !== null)
            width: 600
            implicitWidth: 600
            implicitHeight: confirmCol.implicitHeight + 20
            height: implicitHeight
            radius: 14
            color: root.withAlpha(root.themePalette.bgDeep, 0.94)
            border.width: 1.5
            border.color: confirmCard.isChoice ? root.themePalette.yellow : root.themePalette.red

            ColumnLayout {
              id: confirmCol
              anchors.fill: parent
              anchors.margins: 10
              spacing: 8

              RowLayout {
                Layout.fillWidth: true
                spacing: 10

                Text {
                  Layout.fillWidth: true
                  textFormat: Text.PlainText
                  text: confirmCard.isChoice
                    ? ("? " + (root.pendingChoice ? (root.pendingChoice.prompt || "Choose an option:") : ""))
                    : ("⚠ " + (root.pendingConfirm ? (root.pendingConfirm.reason || "Confirm action?") : ""))
                  color: root.themePalette.fg
                  font.pixelSize: 13
                  font.bold: true
                  wrapMode: Text.Wrap
                }

                Rectangle {
                  visible: !confirmCard.isChoice || confirmCard.choiceOpts.length <= 1
                  Layout.preferredWidth: 74
                  Layout.preferredHeight: 28
                  radius: 14
                  color: confirmCard.isChoice ? root.themePalette.accent : root.themePalette.red
                  Text {
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: confirmCard.isChoice ? "Yes" : "Confirm"
                    color: root.themePalette.bgDeep
                    font.pixelSize: 12
                    font.bold: true
                  }
                  MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: confirmCard.isChoice
                      ? root.postAction("/choice", { approved: true })
                      : root.postAction("/confirm", { approved: true })
                  }
                }

                Rectangle {
                  Layout.preferredWidth: 66
                  Layout.preferredHeight: 28
                  radius: 14
                  color: root.withAlpha(root.themePalette.bgElevated, 0.7)
                  Text {
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: confirmCard.isChoice && confirmCard.choiceOpts.length <= 1 ? "No" : "Cancel"
                    color: root.themePalette.fg
                    font.pixelSize: 12
                  }
                  MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: confirmCard.isChoice
                      ? root.postAction("/choice", { approved: false })
                      : root.postAction("/confirm", { approved: false })
                  }
                }
              }

              Flow {
                visible: confirmCard.isChoice && confirmCard.choiceOpts.length > 1
                Layout.fillWidth: true
                spacing: 6

                Repeater {
                  model: confirmCard.choiceOpts
                  delegate: Rectangle {
                    required property var modelData
                    implicitWidth: optText.implicitWidth + 18
                    implicitHeight: 28
                    radius: 14
                    color: root.withAlpha(root.themePalette.accent, 0.22)
                    border.width: 1
                    border.color: root.themePalette.accent

                    Text {
                      id: optText
                      anchors.centerIn: parent
                      textFormat: Text.PlainText
                      text: modelData.index + ". " + (modelData.name || "")
                      color: root.themePalette.fg
                      font.pixelSize: 12
                      font.bold: true
                    }

                    MouseArea {
                      anchors.fill: parent
                      cursorShape: Qt.PointingHandCursor
                      onClicked: root.postAction("/choice", { index: modelData.index })
                    }
                  }
                }
              }
            }
          }

          // Live transcription card
          Rectangle {
            id: transcriptCard
            visible: root.liveTranscript.length > 0
            width: 600
            implicitWidth: 600
            implicitHeight: transcriptText.implicitHeight + 16
            height: implicitHeight
            radius: 12
            color: root.withAlpha(root.themePalette.bgDeep, 0.88)
            border.width: 1
            border.color: root.agentState === "listening" ? root.withAlpha(root.themePalette.cyan, 0.5) : root.withAlpha(root.themePalette.fg, 0.16)

            Text {
              id: transcriptText
              anchors.fill: parent
              anchors.margins: 8
              text: (root.agentState === "listening" ? "🎙 " : "You: ") + root.liveTranscript
              color: root.agentState === "listening" ? root.themePalette.cyan : root.themePalette.fgSub
              font.pixelSize: 13
              font.italic: root.agentState === "listening" && !root.transcriptFinal
              wrapMode: Text.Wrap
            }
          }

          // Live streaming reply / error card
          Rectangle {
            id: replyCard
            visible: root.lastReply.length > 0 || root.lastError.length > 0
            width: 600
            implicitWidth: 600
            implicitHeight: replyText.implicitHeight + 20
            height: implicitHeight
            radius: 14
            color: root.withAlpha(root.themePalette.bgCard, 0.92)
            border.width: 1
            border.color: root.lastError.length > 0 ? root.withAlpha(root.themePalette.red, 0.8) : root.withAlpha(root.themePalette.fg, 0.20)

            Text {
              id: replyText
              anchors.fill: parent
              anchors.margins: 10
              text: root.lastError.length > 0 ? ("Error: " + root.lastError) : root.lastReply
              color: root.lastError.length > 0 ? root.themePalette.red : root.themePalette.fg
              font.pixelSize: 13
              wrapMode: Text.Wrap
            }
          }

          // Floating input pill
          Rectangle {
            id: pillContainer
            width: 600
            height: 52
            implicitWidth: 600
            implicitHeight: 52
            radius: 26
            color: root.withAlpha(root.themePalette.bg, 0.94)
            border.width: 1.5
            border.color: {
              if (root.agentState === "confirm") return root.themePalette.red;
              if (root.agentState === "listening") return root.themePalette.cyan;
              if (root.agentState === "thinking") return root.themePalette.yellow;
              if (root.agentState === "speaking") return root.themePalette.green;
              if (root.agentState === "acting") return root.themePalette.orange;
              if (root.computerUse) return root.themePalette.orange;
              return root.withAlpha(root.themePalette.fg, 0.22);
            }

            RowLayout {
              anchors.fill: parent
              anchors.leftMargin: 10
              anchors.rightMargin: 10
              spacing: 8

              // Mic / Voice state button
              Rectangle {
                Layout.preferredWidth: 34
                Layout.preferredHeight: 34
                radius: 17
                color: {
                  if (root.agentState === "listening") return root.withAlpha(root.themePalette.cyan, 0.18);
                  if (root.agentState === "speaking") return root.withAlpha(root.themePalette.green, 0.18);
                  if (root.agentState === "thinking") return root.withAlpha(root.themePalette.yellow, 0.18);
                  return root.withAlpha(root.themePalette.bgElevated, 0.65);
                }
                border.width: root.agentState === "listening" ? 2 : 0
                border.color: root.themePalette.cyan
                scale: root.agentState === "listening" ? (1.0 + Math.min(0.22, root.micLevel * 3.5)) : 1.0

                Text {
                  anchors.centerIn: parent
                  text: root.agentState === "listening" ? "●" : (root.agentState === "speaking" ? "🔊" : "🎙")
                  color: root.agentState === "listening" ? root.themePalette.cyan : root.themePalette.fg
                  font.pixelSize: 14
                }

                MouseArea {
                  anchors.fill: parent
                  cursorShape: Qt.PointingHandCursor
                  onClicked: {
                    if (root.agentState === "listening") {
                      root.postAction("/commit");
                    } else {
                      root.postAction("/listen");
                    }
                  }
                }
              }

              // Typing fallback input
              Item {
                Layout.fillWidth: true
                Layout.fillHeight: true

                Text {
                  anchors.verticalCenter: parent.verticalCenter
                  width: parent.width
                  visible: inputField.text.length === 0
                  text: {
                    if (root.agentState === "confirm") return "Say 'yes' or click Confirm (Esc to cancel)";
                    if (root.agentState === "listening") return "Listening... (speak or type, Esc to close)";
                    if (root.agentState === "thinking") return "Thinking... (Esc to interrupt)";
                    if (root.agentState === "speaking") return root.aecActive ? "Speaking... (speak or Esc to interrupt)" : "Speaking... (Esc to interrupt)";
                    if (root.agentState === "acting") return "Acting on desktop... (Esc to interrupt)";
                    return "Ask Milo or press mic...";
                  }
                  color: root.themePalette.fgMuted
                  font.pixelSize: 14
                  elide: Text.ElideRight
                }

                TextInput {
                  id: inputField
                  anchors.verticalCenter: parent.verticalCenter
                  width: parent.width
                  color: root.themePalette.fg
                  font.pixelSize: 14
                  selectByMouse: true
                  clip: true

                  Keys.onReturnPressed: {
                    var q = inputField.text.trim();
                    if (q.length > 0) {
                      inputField.text = "";
                      root.postAction("/ask", { text: q });
                    }
                  }
                  Keys.onEscapePressed: {
                    inputField.text = "";
                    root.handleEscape();
                  }
                }
              }

              // Subtle WebRTC AEC badge
              Rectangle {
                visible: root.aecActive
                Layout.preferredWidth: 34
                Layout.preferredHeight: 22
                radius: 11
                color: root.withAlpha(root.themePalette.cyan, 0.14)
                border.width: 1
                border.color: root.withAlpha(root.themePalette.cyan, 0.35)
                Text {
                  anchors.centerIn: parent
                  text: "AEC"
                  color: root.themePalette.cyan
                  font.pixelSize: 10
                  font.bold: true
                }
              }

              // HUD interactive toggle (visible when cards exist or interactive ON)
              Rectangle {
                visible: root.hudCardsCount > 0 || root.hudInteractive
                Layout.preferredWidth: 42
                Layout.preferredHeight: 28
                radius: 14
                color: root.hudInteractive ? root.withAlpha(root.themePalette.accent, 0.22) : root.withAlpha(root.themePalette.bgElevated, 0.55)
                border.width: 1
                border.color: root.hudInteractive ? root.themePalette.accent : root.withAlpha(root.themePalette.fg, 0.18)

                Text {
                  anchors.centerIn: parent
                  text: "HUD"
                  color: root.hudInteractive ? root.themePalette.accent : root.themePalette.fgMuted
                  font.pixelSize: 10
                  font.bold: true
                }

                MouseArea {
                  anchors.fill: parent
                  cursorShape: Qt.PointingHandCursor
                  onClicked: root.postAction("/prefs", { hud_interactive: !root.hudInteractive })
                }
              }

              // Persisted Audio Out (TTS) toggle
              Rectangle {
                Layout.preferredWidth: 34
                Layout.preferredHeight: 30
                radius: 15
                color: root.audioEnabled ? root.withAlpha(root.themePalette.green, 0.18) : root.withAlpha(root.themePalette.bgElevated, 0.55)
                border.width: 1
                border.color: root.audioEnabled ? root.withAlpha(root.themePalette.green, 0.5) : root.withAlpha(root.themePalette.fg, 0.18)

                Text {
                  anchors.centerIn: parent
                  text: root.audioEnabled ? "🔊" : "🔇"
                  color: root.audioEnabled ? root.themePalette.green : root.themePalette.fgMuted
                  font.pixelSize: 13
                }

                MouseArea {
                  anchors.fill: parent
                  cursorShape: Qt.PointingHandCursor
                  onClicked: root.postAction("/prefs", { audio_enabled: !root.audioEnabled })
                }
              }

              // Explicit Computer-Use arm toggle
              Rectangle {
                Layout.preferredWidth: 54
                Layout.preferredHeight: 30
                radius: 15
                color: root.computerUse ? root.withAlpha(root.themePalette.orange, 0.22) : root.withAlpha(root.themePalette.bgElevated, 0.55)
                border.width: 1
                border.color: root.computerUse ? root.themePalette.orange : root.withAlpha(root.themePalette.fg, 0.18)

                Text {
                  anchors.centerIn: parent
                  text: root.computerUse ? "CU ON" : "CU"
                  color: root.computerUse ? root.themePalette.orange : root.themePalette.fgMuted
                  font.pixelSize: 11
                  font.bold: true
                }

                MouseArea {
                  anchors.fill: parent
                  cursorShape: Qt.PointingHandCursor
                  onClicked: root.postAction("/prefs", { computer_use: !root.computerUse })
                }
              }

              // Command guide help button (?)
              Rectangle {
                Layout.preferredWidth: 28
                Layout.preferredHeight: 28
                radius: 14
                color: root.withAlpha(root.themePalette.bgElevated, 0.60)
                border.width: 1
                border.color: root.withAlpha(root.themePalette.fg, 0.18)

                Text {
                  anchors.centerIn: parent
                  textFormat: Text.PlainText
                  text: "?"
                  color: root.themePalette.fgSub
                  font.pixelSize: 12
                  font.bold: true
                }

                MouseArea {
                  anchors.fill: parent
                  cursorShape: Qt.PointingHandCursor
                  onClicked: root.postAction("/help")
                }
              }

              // Close / Abort button
              Rectangle {
                Layout.preferredWidth: 28
                Layout.preferredHeight: 28
                radius: 14
                color: root.withAlpha(root.themePalette.bgElevated, 0.65)

                Text {
                  anchors.centerIn: parent
                  text: "✕"
                  color: root.themePalette.fgMuted
                  font.pixelSize: 12
                }

                MouseArea {
                  anchors.fill: parent
                  cursorShape: Qt.PointingHandCursor
                  onClicked: root.dismissLocalAndAbort()
                }
              }
            }
          }
        }
      }
    }
  }
}
