import QtQuick
import QtQuick.Effects
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

BarWidget {
  id: root
  moduleName: "sixpanes.milo"
  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  readonly property string daemonUrl: "http://127.0.0.1:41110"
  readonly property string fallbackCmd: "milo toggle"
  readonly property string runtimeDir: Quickshell.env("XDG_RUNTIME_DIR") || "/tmp"
  readonly property string primarySocketPath: runtimeDir + "/milo/events.sock"
  readonly property string fallbackSocketPath: "/tmp/milo-events.sock"
  readonly property string tokenPath: runtimeDir + "/milo/token"

  property string authToken: ""
  property bool connected: false
  property string miloState: "idle"
  property bool pillVisible: false
  property bool audioEnabled: true
  property real ttsVolume: 1.0
  property bool computerUse: false
  property bool wakeEnabled: false
  property bool hudInteractive: false
  property int hudCardsCount: 0
  property bool aecActive: false
  property bool llmOk: false
  property bool ttsOk: false
  property string currentModel: ""
  property string localModelId: ""
  property string modelBackend: "local"
  property string modelBackendLabel: "Local Vulkan"
  property string modelApiUrl: ""
  property string modelApiName: ""
  property bool modelHasApiKey: false
  property var models: []
  property bool popupOpen: false
  property string activeView: "main"
  property bool cuReady: true

  // Wake / VAD persisted state & drafts
  property string wakeName: "Milo"
  property string wakeAliases: "milo, mylo, milou, my low, meelo"
  property real vadSensitivity: 0.50
  property int vadSilenceMs: 850
  property string draftWakeName: "Milo"
  property string draftWakeAliases: "milo, mylo, milou, my low, meelo"
  property real draftVadSensitivity: 0.50
  property int draftVadSilenceMs: 850

  // Computer Use persisted state & drafts
  property int cuMaxSteps: 3
  property int cuCropMaxPx: 512
  property bool confirmYellow: false
  property int draftCuMaxSteps: 3
  property int draftCuCropMaxPx: 512
  property bool draftConfirmYellow: false

  // HUD persisted state & drafts
  property int hudDefaultTtl: 0
  property bool draftHudInteractive: false
  property string draftHudDefaultTtlText: "0"

  // TTS persisted state & drafts
  property string ttsBackend: "auto"
  property string ttsUrl: ""
  property string ttsModel: ""
  property string ttsVoice: ""
  property string draftTtsBackend: "auto"
  property string draftTtsUrl: ""
  property string draftTtsModel: ""
  property string draftTtsVoice: ""
  property real draftTtsVolume: 1.0

  // Model & Endpoint drafts
  property string draftModelApiUrl: ""
  property string draftModelApiName: ""
  property string draftModelApiKey: ""
  property bool draftClearModelKey: false
  property bool modelTesting: false
  property bool modelTestOk: false
  property string modelTestStatus: ""

  // Lifecycle & Doctor state
  property bool startingDaemon: false
  property bool stoppingDaemon: false
  property string lifecycleError: ""
  property bool doctorRunning: false
  property bool doctorFailed: false
  property string doctorGpuBackend: ""
  property real doctorRamGb: 0
  property var doctorChecks: []

  onPopupOpenChanged: {
    if (!popupOpen) activeView = "main"
  }

  function close() {
    popupOpen = false
    activeView = "main"
  }

  function currentViewHeight() {
    if (root.activeView === "wake") return wakeColumn.implicitHeight
    if (root.activeView === "cu") return cuColumn.implicitHeight
    if (root.activeView === "hud") return hudColumn.implicitHeight
    if (root.activeView === "tts") return ttsColumn.implicitHeight
    if (root.activeView === "model") return modelColumn.implicitHeight
    if (root.activeView === "doctor") return doctorColumn.implicitHeight
    return column.implicitHeight
  }

  function syncWakeDraftFromConfig() {
    draftWakeName = wakeName || "Milo"
    draftWakeAliases = wakeAliases
    draftVadSensitivity = clampSensitivity(vadSensitivity)
    draftVadSilenceMs = clampSilenceMs(vadSilenceMs)
  }

  function syncCuDraftFromConfig() {
    draftCuMaxSteps = clampCuSteps(cuMaxSteps)
    draftCuCropMaxPx = clampCropPx(cuCropMaxPx)
    draftConfirmYellow = confirmYellow
  }

  function syncHudDraftFromConfig() {
    draftHudInteractive = hudInteractive
    draftHudDefaultTtlText = String(Math.max(0, Math.round(hudDefaultTtl)))
  }

  function syncTtsDraftFromConfig() {
    draftTtsBackend = ttsBackend || "auto"
    draftTtsUrl = ttsUrl || ""
    draftTtsModel = ttsModel || ""
    draftTtsVoice = ttsVoice || ""
    draftTtsVolume = clampVolume(ttsVolume)
  }

  function syncModelDraftFromConfig() {
    draftModelApiUrl = modelApiUrl || ""
    draftModelApiName = modelApiName || ""
    draftModelApiKey = ""
    draftClearModelKey = false
    modelTestStatus = ""
    modelTestOk = false
  }

  function openDoctorView() {
    activeView = "doctor"
    runDoctor()
  }

  function runDoctor() {
    if (doctorProc.running) return
    doctorRunning = true
    doctorFailed = false
    doctorProc.running = true
  }

  function startMiloDaemon() {
    if (startProc.running || root.connected) return
    root.lifecycleError = ""
    root.startingDaemon = true
    startProc.running = true
  }

  function stopMiloDaemon() {
    if (stopProc.running || !root.connected) return
    root.lifecycleError = ""
    root.stoppingDaemon = true
    stopProc.running = true
  }

  function ttsFormPayload() {
    return {
      tts_backend: root.draftTtsBackend,
      tts_url: root.cleanLabel(root.draftTtsUrl, 256),
      tts_model: root.cleanLabel(root.draftTtsModel, 128),
      tts_voice: root.cleanLabel(root.draftTtsVoice, 128),
      tts_volume: root.clampVolume(root.draftTtsVolume)
    }
  }

  function activeModelDisplay() {
    if (root.modelBackend === "external") {
      return cleanLabel(root.modelApiName || root.currentModel || strings.t("models.backend.custom"), 48)
    }
    var targetId = root.localModelId || root.currentModel
    for (var i = 0; i < root.models.length; i++) {
      if (root.models[i].id === targetId) return root.models[i].label
    }
    return cleanLabel(targetId || strings.t("models.empty"), 48)
  }

  function activeBackendBadgeText() {
    if (root.modelBackendLabel) return root.cleanLabel(root.modelBackendLabel, 24)
    return root.modelBackend === "external"
      ? strings.t("models.backend.custom")
      : strings.t("models.backend.local_vulkan")
  }

  function neutralizeMarkup(value) {
    return String(value || "").replace(/[<>]/g, "").slice(0, 160)
  }

  function cleanLabel(value, maxLen) {
    return String(value || "").replace(/[\r\n\t]+/g, " ").trim().slice(0, maxLen || 80)
  }

  function clampVolume(value) {
    var v = Number(value)
    if (!isFinite(v)) return 1.0
    v = Math.max(0.2, Math.min(1.5, v))
    return Math.round(v * 100) / 100
  }

  function clampSensitivity(value) {
    var v = Number(value)
    if (!isFinite(v)) return 0.50
    v = Math.max(0.20, Math.min(0.85, v))
    return Math.round(v * 100) / 100
  }

  function clampSilenceMs(value) {
    var v = Math.round(Number(value))
    if (!isFinite(v)) return 850
    return Math.max(300, Math.min(3000, v))
  }

  function clampCuSteps(value) {
    var v = Math.round(Number(value))
    if (!isFinite(v)) return 3
    return Math.max(1, Math.min(5, v))
  }

  function clampCropPx(value) {
    var v = Math.round(Number(value))
    if (!isFinite(v)) return 512
    return Math.max(256, Math.min(1024, v))
  }

  function parseNonNegInt(value, fallback) {
    var v = Math.round(Number(value))
    if (!isFinite(v) || v < 0) return fallback
    return Math.min(86400, v)
  }

  function normalizeState(value) {
    var s = String(value || "idle").toLowerCase()
    if (s === "listening" || s === "thinking" || s === "acting" || s === "speaking" || s === "confirm" || s === "idle")
      return s
    return "idle"
  }

  function stateDisplayText() {
    if (!root.connected) return strings.t("state.offline")
    return strings.t("state." + root.miloState)
  }

  function stateDotColor() {
    if (!root.connected) return Commons.Color.muted
    if (root.miloState === "listening") return Commons.Color.urgent
    if (root.miloState === "thinking" || root.miloState === "confirm") return Commons.Color.warning
    if (root.miloState === "acting" || root.miloState === "speaking") return Commons.Color.accent
    return Commons.Color.bar.text
  }

  function applyStatusPayload(data) {
    if (!data || typeof data !== "object") return
    root.connected = true
    root.lifecycleError = ""
    if (data.state !== undefined) root.miloState = normalizeState(data.state)
    if (data.pill_visible !== undefined) root.pillVisible = !!data.pill_visible
    if (data.audio_enabled !== undefined) root.audioEnabled = !!data.audio_enabled
    if (data.tts_volume !== undefined) root.ttsVolume = clampVolume(data.tts_volume)
    if (data.computer_use !== undefined) root.computerUse = !!data.computer_use
    if (data.cu_max_steps !== undefined) root.cuMaxSteps = clampCuSteps(data.cu_max_steps)
    if (data.cu_crop_max_px !== undefined) root.cuCropMaxPx = clampCropPx(data.cu_crop_max_px)
    if (data.confirm_yellow !== undefined) root.confirmYellow = !!data.confirm_yellow
    if (data.wake_enabled !== undefined) root.wakeEnabled = !!data.wake_enabled
    if (data.wake_name !== undefined) root.wakeName = cleanLabel(data.wake_name, 40) || "Milo"
    if (data.wake_aliases !== undefined) root.wakeAliases = cleanLabel(data.wake_aliases, 200)
    if (data.vad_sensitivity !== undefined) root.vadSensitivity = clampSensitivity(data.vad_sensitivity)
    if (data.vad_silence_ms !== undefined) root.vadSilenceMs = clampSilenceMs(data.vad_silence_ms)
    if (data.hud_interactive !== undefined) root.hudInteractive = !!data.hud_interactive
    if (data.hud_default_ttl !== undefined) root.hudDefaultTtl = parseNonNegInt(data.hud_default_ttl, 0)
    if (data.hud_cards_count !== undefined) {
      var n = Number(data.hud_cards_count)
      root.hudCardsCount = isFinite(n) && n >= 0 ? Math.min(999, Math.floor(n)) : 0
    }
    if (data.aec_active !== undefined) root.aecActive = !!data.aec_active
    if (data.llm_ok !== undefined) root.llmOk = !!data.llm_ok
    if (data.tts_ok !== undefined) root.ttsOk = !!data.tts_ok
    if (data.capabilities && typeof data.capabilities === "object" && data.capabilities.cu_ready !== undefined) {
      root.cuReady = !!data.capabilities.cu_ready
    }
    if (data.tts_config && typeof data.tts_config === "object") {
      var tc = data.tts_config
      var b = tc.tts_backend !== undefined ? tc.tts_backend : tc.backend
      var u = tc.tts_url !== undefined ? tc.tts_url : tc.url
      var m = tc.tts_model !== undefined ? tc.tts_model : tc.model
      var v = tc.tts_voice !== undefined ? tc.tts_voice : tc.voice
      if (b !== undefined) root.ttsBackend = cleanLabel(b, 24).toLowerCase() || "auto"
      if (u !== undefined) root.ttsUrl = cleanLabel(u, 256)
      if (m !== undefined) root.ttsModel = cleanLabel(m, 128)
      if (v !== undefined) root.ttsVoice = cleanLabel(v, 128)
    }
    if (data.current_model !== undefined) root.currentModel = cleanLabel(data.current_model, 64)
    if (data.local_model_id !== undefined) root.localModelId = cleanLabel(data.local_model_id, 64)
    if (data.model_backend !== undefined) root.modelBackend = cleanLabel(data.model_backend, 24).toLowerCase() || "local"
    if (data.model_backend_label !== undefined) root.modelBackendLabel = cleanLabel(data.model_backend_label, 32)
    if (data.model_api_url !== undefined) root.modelApiUrl = cleanLabel(data.model_api_url, 256)
    if (data.model_api_name !== undefined) root.modelApiName = cleanLabel(data.model_api_name, 128)
    if (data.model_has_api_key !== undefined) root.modelHasApiKey = !!data.model_has_api_key
    if (Array.isArray(data.models)) {
      var bounded = []
      var limit = Math.min(16, data.models.length)
      for (var i = 0; i < limit; i++) {
        var mod = data.models[i]
        if (!mod || typeof mod !== "object") continue
        var mid = cleanLabel(mod.id, 64)
        if (!mid) continue
        bounded.push({
          id: mid,
          label: cleanLabel(mod.label || mid, 64),
          speed_hint: cleanLabel(mod.speed_hint || "", 32),
          available: mod.available === undefined ? true : !!mod.available
        })
      }
      root.models = bounded
    }
  }

  function applyAuthHeader(xhr) {
    if (root.authToken && root.authToken.length > 0) {
      xhr.setRequestHeader("Authorization", "Bearer " + root.authToken)
    }
  }

  function fetchStatus() {
    var xhr = new XMLHttpRequest()
    xhr.timeout = 1500
    xhr.onreadystatechange = function() {
      if (xhr.readyState !== XMLHttpRequest.DONE) return
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          var payload = JSON.parse(xhr.responseText)
          root.applyStatusPayload(payload)
        } catch (e) {}
      } else {
        root.connected = false
      }
    }
    xhr.open("GET", root.daemonUrl + "/status")
    root.applyAuthHeader(xhr)
    xhr.send()
  }

  function postJson(path, bodyObj, fallbackOnFail) {
    var xhr = new XMLHttpRequest()
    xhr.timeout = 1500
    xhr.onreadystatechange = function() {
      if (xhr.readyState !== XMLHttpRequest.DONE) return
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          if (xhr.responseText && xhr.responseText.trim().length > 0) {
            var payload = JSON.parse(xhr.responseText)
            if (payload && typeof payload === "object" && payload.state !== undefined) {
              root.applyStatusPayload(payload)
              return
            }
          }
        } catch (e) {}
        root.fetchStatus()
      } else if (fallbackOnFail && root.bar) {
        root.connected = false
        root.bar.run(root.fallbackCmd)
      }
    }
    xhr.open("POST", root.daemonUrl + path)
    xhr.setRequestHeader("Content-Type", "application/json")
    root.applyAuthHeader(xhr)
    xhr.send(JSON.stringify(bodyObj || {}))
  }

  function postJsonWithCallback(path, bodyObj, timeoutMs, cb) {
    var xhr = new XMLHttpRequest()
    xhr.timeout = timeoutMs || 6000
    xhr.onreadystatechange = function() {
      if (xhr.readyState !== XMLHttpRequest.DONE) return
      var payload = null
      try {
        if (xhr.responseText && xhr.responseText.trim().length > 0) {
          payload = JSON.parse(xhr.responseText)
        }
      } catch (e) {}
      if (cb) cb(xhr.status, payload)
    }
    xhr.open("POST", root.daemonUrl + path)
    xhr.setRequestHeader("Content-Type", "application/json")
    root.applyAuthHeader(xhr)
    xhr.send(JSON.stringify(bodyObj || {}))
  }

  function togglePill() {
    if (!root.connected) {
      if (root.bar) root.bar.run(root.fallbackCmd)
      return
    }
    root.postJson("/toggle", {}, true)
  }

  function handleMiddleClick() {
    if (!root.connected) return
    if (root.miloState === "listening" || root.miloState === "thinking" || root.miloState === "acting" || root.miloState === "speaking") {
      root.postJson("/abort", {}, false)
    } else {
      root.postJson("/prefs", { audio_enabled: !root.audioEnabled }, false)
    }
  }

  function adjustVolume(delta) {
    if (!root.connected || delta === 0) return
    var step = delta > 0 ? 0.05 : -0.05
    var nextVol = clampVolume(root.ttsVolume + step)
    root.ttsVolume = nextVol
    root.postJson("/prefs", { tts_volume: nextVol }, false)
  }

  Component.onCompleted: {
    tokenProc.running = true
    root.fetchStatus()
  }

  Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  Process {
    id: tokenProc
    command: ["sh", "-c", "[ -r \"$1\" ] && cat \"$1\" || true", "sh", root.tokenPath]
    stdout: StdioCollector {
      onStreamFinished: {
        var nextTok = String(this.text || "").trim()
        if (nextTok !== root.authToken) {
          root.authToken = nextTok
          root.fetchStatus()
        }
      }
    }
  }

  Process {
    id: startProc
    command: ["sh", "-c", "PATH=\"$HOME/.local/bin:$PATH\" milo up"]
    stderr: StdioCollector {
      onStreamFinished: {
        var errTxt = root.cleanLabel(this.text || "", 140)
        if (errTxt && !root.connected) {
          root.lifecycleError = errTxt
        }
      }
    }
    onExited: function(exitCode) {
      root.startingDaemon = false
      if (exitCode !== 0 && !root.lifecycleError) {
        root.lifecycleError = strings.t("offline.hint")
      }
      tokenProc.running = true
      root.fetchStatus()
      eventSock.connected = false
      eventSock.connected = true
    }
  }

  Process {
    id: stopProc
    command: ["sh", "-c", "PATH=\"$HOME/.local/bin:$PATH\" milo down"]
    onExited: {
      root.stoppingDaemon = false
      root.connected = false
      root.miloState = "idle"
      root.pillVisible = false
    }
  }

  Process {
    id: doctorProc
    command: ["sh", "-c", "PATH=\"$HOME/.local/bin:$PATH\" milo doctor --json"]
    stdout: StdioCollector {
      onStreamFinished: {
        root.doctorRunning = false
        try {
          var rep = JSON.parse(String(this.text || "{}"))
          if (rep && Array.isArray(rep.checks)) {
            root.doctorGpuBackend = root.cleanLabel(rep.gpu_backend || "", 24).toUpperCase()
            var r = Number(rep.ram_gb)
            root.doctorRamGb = isFinite(r) && r > 0 ? r : 0
            var rows = []
            var limit = Math.min(20, rep.checks.length)
            for (var i = 0; i < limit; i++) {
              var c = rep.checks[i]
              if (!c || typeof c !== "object") continue
              rows.push({
                name: root.cleanLabel(c.name || "", 32),
                ok: !!c.ok,
                detail: root.cleanLabel(c.detail || "", 96)
              })
            }
            root.doctorChecks = rows
            root.doctorFailed = false
            return
          }
        } catch (e) {}
        root.doctorFailed = true
      }
    }
    onExited: function(exitCode) {
      if (root.doctorRunning) {
        root.doctorRunning = false
        if (exitCode !== 0 && root.doctorChecks.length === 0) {
          root.doctorFailed = true
        }
      }
    }
  }

  Socket {
    id: eventSock
    path: root.primarySocketPath
    connected: true
    parser: SplitParser {
      onRead: function(line) {
        var s = String(line || "").trim()
        if (!s || s.length > 16384) return
        try {
          var ev = JSON.parse(s)
          if (ev && typeof ev === "object") {
            if (ev.data && typeof ev.data === "object") {
              root.applyStatusPayload(ev.data)
            } else {
              root.applyStatusPayload(ev)
            }
          }
        } catch (e) {}
      }
    }
    onConnectionStateChanged: {
      if (connected) {
        root.fetchStatus()
      } else {
        root.connected = false
      }
    }
  }

  Timer {
    id: reconnectTimer
    interval: 1000
    repeat: true
    running: !eventSock.connected
    onTriggered: {
      if (!tokenProc.running) tokenProc.running = true
      eventSock.connected = false
      eventSock.path = (eventSock.path === root.primarySocketPath)
        ? root.fallbackSocketPath
        : root.primarySocketPath
      eventSock.connected = true
    }
  }

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    active: root.connected && root.miloState !== "idle"
    hasVisualContent: true
    labelVisible: false
    fixedWidth: iconRow.implicitWidth + Style.space(14)
    tooltipText: root.neutralizeMarkup(
      strings.t("tooltip.format")
        .arg(root.stateDisplayText())
        .arg(root.connected && root.wakeEnabled ? strings.t("tooltip.wake_on") : "")
    )
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.RightButton) {
        root.popupOpen = !root.popupOpen
        if (root.popupOpen) root.fetchStatus()
      } else if (mouseButton === Qt.MiddleButton) {
        root.handleMiddleClick()
      } else if (mouseButton === Qt.LeftButton) {
        root.togglePill()
      }
    }
    onWheelMoved: function(delta) {
      root.adjustVolume(delta)
    }

    Row {
      id: iconRow
      anchors.centerIn: parent
      spacing: Style.space(4)

      Item {
        width: Style.space(18)
        height: Style.space(18)
        anchors.verticalCenter: parent.verticalCenter

        Image {
          id: puppyImg
          anchors.fill: parent
          source: Qt.resolvedUrl("icons/milo-puppy.svg")
          sourceSize.width: 36
          sourceSize.height: 36
          smooth: true
          visible: false
        }

        MultiEffect {
          anchors.fill: puppyImg
          source: puppyImg
          colorization: 1.0
          colorizationColor: button.active ? button.activeColor : button.foreground
        }
      }
    }

    Rectangle {
      id: statusDot
      width: Style.space(6)
      height: Style.space(6)
      radius: width / 2
      anchors.right: parent.right
      anchors.rightMargin: Style.space(3)
      anchors.bottom: parent.bottom
      anchors.bottomMargin: Style.space(4)
      color: root.stateDotColor()
      border.width: 1
      border.color: Commons.Color.bar.background

      Behavior on color {
        ColorAnimation { duration: Style.duration(160); easing.type: Easing.OutCubic }
      }
    }

    Rectangle {
      id: wakeMicDot
      visible: root.connected && root.wakeEnabled
      width: Style.space(5)
      height: Style.space(5)
      radius: width / 2
      anchors.right: parent.right
      anchors.rightMargin: Style.space(3)
      anchors.top: parent.top
      anchors.topMargin: Style.space(4)
      color: Commons.Color.urgent
    }
  }

  PopupCard {
    id: popup
    anchorItem: root
    bar: root.bar
    owner: root
    open: root.popupOpen
    contentWidth: popup.fittedContentWidth(Style.space(320))
    contentHeight: popup.fittedContentHeight(root.currentViewHeight())

    // ------------------------------------------------------------------
    // VIEW: main
    // ------------------------------------------------------------------
    Column {
      id: column
      visible: root.activeView === "main"
      width: parent.width
      spacing: Style.space(8)

      // Header row: Milo + ? command guide button + live state badge
      Row {
        width: parent.width
        spacing: Style.space(6)

        Text {
          textFormat: Text.PlainText
          text: strings.t("title")
          color: Commons.Color.popups.text
          font.family: Style.font.family
          font.pixelSize: Style.font.subtitle
          font.bold: true
          anchors.verticalCenter: parent.verticalCenter
          width: parent.width - helpHeaderBtn.implicitWidth - stateBadge.implicitWidth - Style.space(12)
        }

        Button {
          id: helpHeaderBtn
          bordered: true
          enabled: root.connected
          opacity: root.connected ? 1.0 : 0.45
          text: strings.t("action.help")
          fontSize: Style.font.caption
          horizontalPadding: Style.space(7)
          verticalPadding: Style.space(2)
          anchors.verticalCenter: parent.verticalCenter
          onClicked: {
            if (!root.connected) return
            root.postJson("/help", {}, false)
          }
        }

        BorderSurface {
          id: stateBadge
          implicitWidth: stateBadgeRow.implicitWidth + Style.space(12)
          implicitHeight: stateBadgeRow.implicitHeight + Style.space(4)
          radius: Style.cornerRadius
          color: Style.normalFillFor(Commons.Color.popups.text, Commons.Color.accent)
          borderSpec: Border.controlSpec("normal", Commons.Color.popups.text, Commons.Color.accent)

          Row {
            id: stateBadgeRow
            anchors.centerIn: parent
            spacing: Style.space(5)

            Rectangle {
              width: Style.space(6)
              height: Style.space(6)
              radius: width / 2
              color: root.stateDotColor()
              anchors.verticalCenter: parent.verticalCenter
            }

            Text {
              textFormat: Text.PlainText
              text: root.stateDisplayText()
              color: Commons.Color.popups.text
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
            }
          }
        }
      }

      // Offline card: Start Milo (milo up) + Doctor directly in popup
      BorderSurface {
        visible: !root.connected
        width: parent.width
        implicitHeight: offlineCol.implicitHeight + Style.space(14)
        radius: Style.cornerRadius
        color: Style.normalFillFor(Commons.Color.popups.text, Commons.Color.warning)
        borderSpec: Border.controlSpec("normal", Commons.Color.popups.text, Commons.Color.warning)

        Column {
          id: offlineCol
          anchors.fill: parent
          anchors.margins: Style.space(7)
          spacing: Style.space(6)

          Text {
            textFormat: Text.PlainText
            text: strings.t("offline.title")
            color: Commons.Color.warning
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
            font.bold: true
          }

          Text {
            width: parent.width
            wrapMode: Text.WordWrap
            textFormat: Text.PlainText
            text: root.lifecycleError ? root.lifecycleError : strings.t("offline.hint")
            color: Commons.Color.popups.text
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
          }

          Row {
            width: parent.width
            spacing: Style.space(6)

            Button {
              width: (parent.width - Style.space(6)) * 0.62
              bordered: true
              selected: true
              enabled: !root.startingDaemon
              text: root.startingDaemon ? strings.t("action.starting_milo") : strings.t("action.start_milo")
              fontSize: Style.font.caption
              onClicked: root.startMiloDaemon()
            }

            Button {
              width: (parent.width - Style.space(6)) * 0.38
              bordered: true
              text: strings.t("action.doctor")
              fontSize: Style.font.caption
              onClicked: root.openDoctorView()
            }
          }
        }
      }

      PanelSeparator { width: parent.width }

      // Quick Actions section (every toggle row has a consistent ⚙ button)
      Text {
        textFormat: Text.PlainText
        text: strings.t("section.actions")
        color: Commons.Color.muted
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        font.bold: true
      }

      Column {
        width: parent.width
        spacing: Style.space(4)

        // Computer Use row
        Row {
          width: parent.width
          height: Math.max(cuLabel.implicitHeight, cuSwitch.implicitHeight, cuGearBtn.implicitHeight)
          spacing: Style.space(4)

          Text {
            id: cuLabel
            textFormat: Text.PlainText
            text: strings.t("action.computer_use")
            color: root.cuReady ? Commons.Color.popups.text : Commons.Color.muted
            font.family: Style.font.family
            font.pixelSize: Style.font.body
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width - cuGearBtn.implicitWidth - cuSwitch.implicitWidth - (cuSetupBtn.visible ? cuSetupBtn.implicitWidth + Style.space(12) : Style.space(8))
          }

          Button {
            id: cuSetupBtn
            visible: !root.cuReady
            bordered: true
            text: strings.t("action.setup")
            fontSize: Style.font.caption
            horizontalPadding: Style.space(6)
            verticalPadding: Style.space(2)
            anchors.verticalCenter: parent.verticalCenter
            onClicked: {
              if (root.bar) root.bar.run("xdg-terminal-exec -e milo setup cu")
              root.close()
            }
          }

          Button {
            id: cuGearBtn
            bordered: false
            text: "⚙"
            fontSize: Style.font.body
            horizontalPadding: Style.space(4)
            verticalPadding: Style.space(2)
            anchors.verticalCenter: parent.verticalCenter
            onClicked: {
              root.syncCuDraftFromConfig()
              root.activeView = "cu"
            }
          }

          ToggleSwitch {
            id: cuSwitch
            enabled: root.connected && root.cuReady
            opacity: (root.connected && root.cuReady) ? 1.0 : 0.45
            checked: root.computerUse
            trackHeight: Style.space(18)
            anchors.verticalCenter: parent.verticalCenter
            onToggled: {
              if (!root.connected || !root.cuReady) return
              root.postJson("/prefs", { computer_use: !root.computerUse }, false)
            }
          }
        }

        // Voice Out row
        Row {
          width: parent.width
          height: Math.max(voLabel.implicitHeight, voSwitch.implicitHeight, voGearBtn.implicitHeight)
          spacing: Style.space(4)

          Text {
            id: voLabel
            textFormat: Text.PlainText
            text: strings.t("action.voice_out")
            color: Commons.Color.popups.text
            font.family: Style.font.family
            font.pixelSize: Style.font.body
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width - voSwitch.implicitWidth - voGearBtn.implicitWidth - Style.space(8)
          }

          Button {
            id: voGearBtn
            bordered: false
            text: "⚙"
            fontSize: Style.font.body
            horizontalPadding: Style.space(4)
            verticalPadding: Style.space(2)
            anchors.verticalCenter: parent.verticalCenter
            onClicked: {
              root.syncTtsDraftFromConfig()
              root.activeView = "tts"
            }
          }

          ToggleSwitch {
            id: voSwitch
            enabled: root.connected
            opacity: root.connected ? 1.0 : 0.45
            checked: root.audioEnabled
            trackHeight: Style.space(18)
            anchors.verticalCenter: parent.verticalCenter
            onToggled: {
              if (!root.connected) return
              root.postJson("/prefs", { audio_enabled: !root.audioEnabled }, false)
            }
          }
        }

        // Wake Word row
        Row {
          width: parent.width
          height: Math.max(wwLabel.implicitHeight, wwSwitch.implicitHeight, wwGearBtn.implicitHeight)
          spacing: Style.space(4)

          Text {
            id: wwLabel
            textFormat: Text.PlainText
            text: strings.t("action.wake_word") + " · " + (root.wakeName || "Milo")
            elide: Text.ElideRight
            color: Commons.Color.popups.text
            font.family: Style.font.family
            font.pixelSize: Style.font.body
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width - wwSwitch.implicitWidth - wwGearBtn.implicitWidth - Style.space(8)
          }

          Button {
            id: wwGearBtn
            bordered: false
            text: "⚙"
            fontSize: Style.font.body
            horizontalPadding: Style.space(4)
            verticalPadding: Style.space(2)
            anchors.verticalCenter: parent.verticalCenter
            onClicked: {
              root.syncWakeDraftFromConfig()
              root.activeView = "wake"
            }
          }

          ToggleSwitch {
            id: wwSwitch
            enabled: root.connected
            opacity: root.connected ? 1.0 : 0.45
            checked: root.wakeEnabled
            trackHeight: Style.space(18)
            anchors.verticalCenter: parent.verticalCenter
            onToggled: {
              if (!root.connected) return
              root.postJson("/prefs", { wake_enabled: !root.wakeEnabled }, false)
            }
          }
        }

        // HUD Mode row
        Row {
          width: parent.width
          height: Math.max(hudLabel.implicitHeight, hudSwitch.implicitHeight, hudGearBtn.implicitHeight)
          spacing: Style.space(4)

          Text {
            id: hudLabel
            textFormat: Text.PlainText
            text: strings.t("action.hud_mode") + ": " + (root.hudInteractive ? strings.t("hud.interactive") : strings.t("hud.click_through"))
            elide: Text.ElideRight
            color: Commons.Color.popups.text
            font.family: Style.font.family
            font.pixelSize: Style.font.body
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width - hudSwitch.implicitWidth - hudGearBtn.implicitWidth - Style.space(8)
          }

          Button {
            id: hudGearBtn
            bordered: false
            text: "⚙"
            fontSize: Style.font.body
            horizontalPadding: Style.space(4)
            verticalPadding: Style.space(2)
            anchors.verticalCenter: parent.verticalCenter
            onClicked: {
              root.syncHudDraftFromConfig()
              root.activeView = "hud"
            }
          }

          ToggleSwitch {
            id: hudSwitch
            enabled: root.connected
            opacity: root.connected ? 1.0 : 0.45
            checked: root.hudInteractive
            trackHeight: Style.space(18)
            anchors.verticalCenter: parent.verticalCenter
            onToggled: {
              if (!root.connected) return
              root.postJson("/prefs", { hud_interactive: !root.hudInteractive }, false)
            }
          }
        }

        Button {
          visible: root.connected && root.hudCardsCount > 0
          width: parent.width
          bordered: true
          text: strings.t("action.clear_hud_count").arg(Commons.I18n.formatNumber(root.hudCardsCount))
          onClicked: root.postJson("/hud/clear", {}, false)
        }
      }

      PanelSeparator { width: parent.width }

      // Compact Active Model Row (drill-down into "model")
      Text {
        textFormat: Text.PlainText
        text: strings.t("section.models")
        color: Commons.Color.muted
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        font.bold: true
      }

      Row {
        width: parent.width
        height: Math.max(activeModelText.implicitHeight, backendBadge.implicitHeight, modelGearBtn.implicitHeight)
        spacing: Style.space(6)

        Text {
          id: activeModelText
          textFormat: Text.PlainText
          text: root.activeModelDisplay()
          elide: Text.ElideRight
          color: Commons.Color.popups.text
          font.family: Style.font.family
          font.pixelSize: Style.font.body
          anchors.verticalCenter: parent.verticalCenter
          width: parent.width - backendBadge.implicitWidth - modelGearBtn.implicitWidth - Style.space(12)
        }

        BorderSurface {
          id: backendBadge
          implicitWidth: badgeText.implicitWidth + Style.space(10)
          implicitHeight: badgeText.implicitHeight + Style.space(4)
          radius: Style.cornerRadius
          color: Style.normalFillFor(Commons.Color.popups.text, Commons.Color.accent)
          borderSpec: Border.controlSpec("normal", Commons.Color.popups.text, Commons.Color.accent)
          anchors.verticalCenter: parent.verticalCenter

          Text {
            id: badgeText
            anchors.centerIn: parent
            textFormat: Text.PlainText
            text: root.activeBackendBadgeText()
            color: Commons.Color.popups.text
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
          }
        }

        Button {
          id: modelGearBtn
          bordered: false
          text: "⚙"
          fontSize: Style.font.body
          horizontalPadding: Style.space(4)
          verticalPadding: Style.space(2)
          anchors.verticalCenter: parent.verticalCenter
          onClicked: {
            root.syncModelDraftFromConfig()
            root.activeView = "model"
          }
        }
      }

      PanelSeparator { width: parent.width }

      // Health strip + integrated lifecycle actions (Doctor, Restart, Stop)
      Row {
        width: parent.width
        spacing: Style.space(10)

        Row {
          spacing: Style.space(4)
          Rectangle {
            width: Style.space(6); height: Style.space(6); radius: width / 2
            anchors.verticalCenter: parent.verticalCenter
            color: root.connected && root.aecActive ? Commons.Color.accent : Commons.Color.muted
          }
          Text {
            textFormat: Text.PlainText
            text: strings.t("status.aec")
            color: root.connected && root.aecActive ? Commons.Color.popups.text : Commons.Color.muted
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
          }
        }

        Row {
          spacing: Style.space(4)
          Rectangle {
            width: Style.space(6); height: Style.space(6); radius: width / 2
            anchors.verticalCenter: parent.verticalCenter
            color: root.connected && root.llmOk ? Commons.Color.accent : Commons.Color.urgent
          }
          Text {
            textFormat: Text.PlainText
            text: strings.t("status.llm")
            color: root.connected && root.llmOk ? Commons.Color.popups.text : Commons.Color.muted
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
          }
        }

        Row {
          spacing: Style.space(4)
          Rectangle {
            width: Style.space(6); height: Style.space(6); radius: width / 2
            anchors.verticalCenter: parent.verticalCenter
            color: root.connected && root.ttsOk ? Commons.Color.accent : Commons.Color.urgent
          }
          Text {
            textFormat: Text.PlainText
            text: strings.t("status.tts")
            color: root.connected && root.ttsOk ? Commons.Color.popups.text : Commons.Color.muted
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
          }
        }
      }

      Row {
        visible: root.connected
        width: parent.width
        spacing: Style.space(6)

        Button {
          width: (parent.width - Style.space(12)) / 3
          bordered: true
          text: strings.t("action.doctor")
          fontSize: Style.font.caption
          onClicked: root.openDoctorView()
        }

        Button {
          width: (parent.width - Style.space(12)) / 3
          bordered: true
          text: strings.t("action.restart")
          fontSize: Style.font.caption
          onClicked: root.postJson("/restart", {}, false)
        }

        Button {
          width: (parent.width - Style.space(12)) / 3
          bordered: true
          enabled: !root.stoppingDaemon
          text: strings.t("action.stop_milo")
          fontSize: Style.font.caption
          onClicked: root.stopMiloDaemon()
        }
      }
    }

    // ------------------------------------------------------------------
    // VIEW: wake ("Companion Name & Wake")
    // ------------------------------------------------------------------
    Column {
      id: wakeColumn
      visible: root.activeView === "wake"
      width: parent.width
      spacing: Style.space(8)

      Row {
        width: parent.width
        spacing: Style.space(8)

        Button {
          bordered: true
          text: strings.t("nav.back")
          fontSize: Style.font.caption
          horizontalPadding: Style.space(8)
          verticalPadding: Style.space(3)
          anchors.verticalCenter: parent.verticalCenter
          onClicked: root.activeView = "main"
        }

        Text {
          textFormat: Text.PlainText
          text: strings.t("wake.title")
          color: Commons.Color.popups.text
          font.family: Style.font.family
          font.pixelSize: Style.font.subtitle
          font.bold: true
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      PanelSeparator { width: parent.width }

      Column {
        width: parent.width
        spacing: Style.space(2)
        Text {
          textFormat: Text.PlainText
          text: strings.t("wake.name")
          color: Commons.Color.muted
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
        }
        TextField {
          width: parent.width
          verticalPadding: Style.space(4)
          font.pixelSize: Style.font.caption
          foreground: Commons.Color.popups.text
          placeholderText: strings.t("wake.name.placeholder")
          text: root.draftWakeName
          onTextEdited: root.draftWakeName = text
        }
      }

      Column {
        width: parent.width
        spacing: Style.space(2)
        Text {
          textFormat: Text.PlainText
          text: strings.t("wake.aliases")
          color: Commons.Color.muted
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
        }
        TextField {
          width: parent.width
          verticalPadding: Style.space(4)
          font.pixelSize: Style.font.caption
          foreground: Commons.Color.popups.text
          placeholderText: strings.t("wake.aliases.placeholder")
          text: root.draftWakeAliases
          onTextEdited: root.draftWakeAliases = text
        }
      }

      Text {
        textFormat: Text.PlainText
        text: strings.t("wake.sensitivity")
        color: Commons.Color.muted
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        font.bold: true
      }

      Flow {
        width: parent.width
        spacing: Style.space(4)

        Repeater {
          model: [
            { val: 0.35, key: "wake.sens.relaxed" },
            { val: 0.50, key: "wake.sens.balanced" },
            { val: 0.65, key: "wake.sens.strict" }
          ]
          delegate: Button {
            required property var modelData
            bordered: true
            selected: Math.abs(root.draftVadSensitivity - modelData.val) < 0.03
            text: strings.t(modelData.key)
            fontSize: Style.font.caption
            horizontalPadding: Style.space(7)
            verticalPadding: Style.space(3)
            onClicked: root.draftVadSensitivity = modelData.val
          }
        }
      }

      Text {
        textFormat: Text.PlainText
        text: strings.t("wake.silence")
        color: Commons.Color.muted
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        font.bold: true
      }

      Flow {
        width: parent.width
        spacing: Style.space(4)

        Repeater {
          model: [600, 850, 1100]
          delegate: Button {
            required property int modelData
            bordered: true
            selected: root.draftVadSilenceMs === modelData
            text: strings.t("wake.silence.ms").arg(Commons.I18n.formatNumber(modelData))
            fontSize: Style.font.caption
            horizontalPadding: Style.space(8)
            verticalPadding: Style.space(3)
            onClicked: root.draftVadSilenceMs = modelData
          }
        }
      }

      PanelSeparator { width: parent.width }

      Button {
        width: parent.width
        bordered: true
        selected: true
        text: strings.t("nav.save")
        onClicked: {
          var payload = {
            wake_name: root.cleanLabel(root.draftWakeName, 40) || "Milo",
            wake_aliases: root.cleanLabel(root.draftWakeAliases, 200),
            vad_sensitivity: root.clampSensitivity(root.draftVadSensitivity),
            vad_silence_ms: root.clampSilenceMs(root.draftVadSilenceMs)
          }
          root.wakeName = payload.wake_name
          root.wakeAliases = payload.wake_aliases
          root.vadSensitivity = payload.vad_sensitivity
          root.vadSilenceMs = payload.vad_silence_ms
          root.postJson("/prefs", payload, false)
          root.activeView = "main"
        }
      }
    }

    // ------------------------------------------------------------------
    // VIEW: cu ("Computer Use Settings")
    // ------------------------------------------------------------------
    Column {
      id: cuColumn
      visible: root.activeView === "cu"
      width: parent.width
      spacing: Style.space(8)

      Row {
        width: parent.width
        spacing: Style.space(8)

        Button {
          bordered: true
          text: strings.t("nav.back")
          fontSize: Style.font.caption
          horizontalPadding: Style.space(8)
          verticalPadding: Style.space(3)
          anchors.verticalCenter: parent.verticalCenter
          onClicked: root.activeView = "main"
        }

        Text {
          textFormat: Text.PlainText
          text: strings.t("cu.title")
          color: Commons.Color.popups.text
          font.family: Style.font.family
          font.pixelSize: Style.font.subtitle
          font.bold: true
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      PanelSeparator { width: parent.width }

      // hypruse readiness row
      Row {
        width: parent.width
        spacing: Style.space(6)

        Text {
          textFormat: Text.PlainText
          text: strings.t("cu.hypruse")
          color: Commons.Color.popups.text
          font.family: Style.font.family
          font.pixelSize: Style.font.body
          anchors.verticalCenter: parent.verticalCenter
          width: parent.width - cuReadyLabel.implicitWidth - (cuViewSetupBtn.visible ? cuViewSetupBtn.implicitWidth + Style.space(12) : Style.space(6))
        }

        Text {
          id: cuReadyLabel
          textFormat: Text.PlainText
          text: root.cuReady ? strings.t("cu.ready") : strings.t("cu.missing")
          color: root.cuReady ? Commons.Color.accent : Commons.Color.warning
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
          font.bold: true
          anchors.verticalCenter: parent.verticalCenter
        }

        Button {
          id: cuViewSetupBtn
          visible: !root.cuReady
          bordered: true
          text: strings.t("action.setup")
          fontSize: Style.font.caption
          horizontalPadding: Style.space(8)
          verticalPadding: Style.space(2)
          anchors.verticalCenter: parent.verticalCenter
          onClicked: {
            if (root.bar) root.bar.run("xdg-terminal-exec -e milo setup cu")
            root.close()
          }
        }
      }

      Text {
        textFormat: Text.PlainText
        text: strings.t("cu.max_steps")
        color: Commons.Color.muted
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        font.bold: true
      }

      Flow {
        width: parent.width
        spacing: Style.space(4)

        Repeater {
          model: [1, 2, 3, 4, 5]
          delegate: Button {
            required property int modelData
            bordered: true
            selected: root.draftCuMaxSteps === modelData
            text: Commons.I18n.formatNumber(modelData)
            fontSize: Style.font.caption
            horizontalPadding: Style.space(10)
            verticalPadding: Style.space(3)
            onClicked: root.draftCuMaxSteps = modelData
          }
        }
      }

      Text {
        textFormat: Text.PlainText
        text: strings.t("cu.crop_px")
        color: Commons.Color.muted
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        font.bold: true
      }

      Flow {
        width: parent.width
        spacing: Style.space(4)

        Repeater {
          model: [384, 512, 768]
          delegate: Button {
            required property int modelData
            bordered: true
            selected: root.draftCuCropMaxPx === modelData
            text: strings.t("cu.crop_px_val").arg(Commons.I18n.formatNumber(modelData))
            fontSize: Style.font.caption
            horizontalPadding: Style.space(8)
            verticalPadding: Style.space(3)
            onClicked: root.draftCuCropMaxPx = modelData
          }
        }
      }

      Row {
        width: parent.width
        height: Math.max(cyLabel.implicitHeight, cySwitch.implicitHeight)

        Text {
          id: cyLabel
          textFormat: Text.PlainText
          text: strings.t("cu.confirm_yellow")
          color: Commons.Color.popups.text
          font.family: Style.font.family
          font.pixelSize: Style.font.body
          anchors.verticalCenter: parent.verticalCenter
          width: parent.width - cySwitch.implicitWidth
        }

        ToggleSwitch {
          id: cySwitch
          checked: root.draftConfirmYellow
          trackHeight: Style.space(18)
          anchors.verticalCenter: parent.verticalCenter
          onToggled: root.draftConfirmYellow = !root.draftConfirmYellow
        }
      }

      BorderSurface {
        width: parent.width
        implicitHeight: safetyCol.implicitHeight + Style.space(12)
        radius: Style.cornerRadius
        color: Style.normalFillFor(Commons.Color.popups.text, Commons.Color.accent)
        borderSpec: Border.controlSpec("normal", Commons.Color.popups.text, Commons.Color.accent)

        Column {
          id: safetyCol
          anchors.fill: parent
          anchors.margins: Style.space(6)
          spacing: Style.space(2)

          Text {
            textFormat: Text.PlainText
            text: strings.t("cu.safety_title")
            color: Commons.Color.popups.text
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
            font.bold: true
          }

          Text {
            width: parent.width
            wrapMode: Text.WordWrap
            textFormat: Text.PlainText
            text: strings.t("cu.safety_summary")
            color: Commons.Color.muted
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
          }
        }
      }

      PanelSeparator { width: parent.width }

      Button {
        width: parent.width
        bordered: true
        selected: true
        text: strings.t("nav.save")
        onClicked: {
          var payload = {
            cu_max_steps: root.clampCuSteps(root.draftCuMaxSteps),
            cu_crop_max_px: root.clampCropPx(root.draftCuCropMaxPx),
            confirm_yellow: root.draftConfirmYellow
          }
          root.cuMaxSteps = payload.cu_max_steps
          root.cuCropMaxPx = payload.cu_crop_max_px
          root.confirmYellow = payload.confirm_yellow
          root.postJson("/prefs", payload, false)
          root.activeView = "main"
        }
      }
    }

    // ------------------------------------------------------------------
    // VIEW: hud ("HUD Settings")
    // ------------------------------------------------------------------
    Column {
      id: hudColumn
      visible: root.activeView === "hud"
      width: parent.width
      spacing: Style.space(8)

      Row {
        width: parent.width
        spacing: Style.space(8)

        Button {
          bordered: true
          text: strings.t("nav.back")
          fontSize: Style.font.caption
          horizontalPadding: Style.space(8)
          verticalPadding: Style.space(3)
          anchors.verticalCenter: parent.verticalCenter
          onClicked: root.activeView = "main"
        }

        Text {
          textFormat: Text.PlainText
          text: strings.t("hud.title")
          color: Commons.Color.popups.text
          font.family: Style.font.family
          font.pixelSize: Style.font.subtitle
          font.bold: true
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      PanelSeparator { width: parent.width }

      Row {
        width: parent.width
        height: Math.max(hudDefLabel.implicitHeight, hudDefSwitch.implicitHeight)

        Text {
          id: hudDefLabel
          textFormat: Text.PlainText
          text: strings.t("hud.default_mode") + ": " + (root.draftHudInteractive ? strings.t("hud.interactive") : strings.t("hud.click_through"))
          color: Commons.Color.popups.text
          font.family: Style.font.family
          font.pixelSize: Style.font.body
          anchors.verticalCenter: parent.verticalCenter
          width: parent.width - hudDefSwitch.implicitWidth
        }

        ToggleSwitch {
          id: hudDefSwitch
          checked: root.draftHudInteractive
          trackHeight: Style.space(18)
          anchors.verticalCenter: parent.verticalCenter
          onToggled: root.draftHudInteractive = !root.draftHudInteractive
        }
      }

      Text {
        textFormat: Text.PlainText
        text: strings.t("hud.ttl")
        color: Commons.Color.muted
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        font.bold: true
      }

      Flow {
        width: parent.width
        spacing: Style.space(4)

        Repeater {
          model: [10, 30, 60, 120, 0]
          delegate: Button {
            required property int modelData
            bordered: true
            selected: root.parseNonNegInt(root.draftHudDefaultTtlText, -1) === modelData
            text: modelData === 0
              ? strings.t("hud.ttl.keep")
              : strings.t("hud.ttl.seconds").arg(Commons.I18n.formatNumber(modelData))
            fontSize: Style.font.caption
            horizontalPadding: Style.space(7)
            verticalPadding: Style.space(3)
            onClicked: root.draftHudDefaultTtlText = String(modelData)
          }
        }
      }

      Column {
        width: parent.width
        spacing: Style.space(2)
        Text {
          textFormat: Text.PlainText
          text: strings.t("hud.ttl.custom")
          color: Commons.Color.muted
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
        }
        TextField {
          width: parent.width
          verticalPadding: Style.space(4)
          font.pixelSize: Style.font.caption
          foreground: Commons.Color.popups.text
          validator: IntValidator { bottom: 0; top: 86400 }
          text: root.draftHudDefaultTtlText
          onTextEdited: root.draftHudDefaultTtlText = text
        }
      }

      PanelSeparator { width: parent.width }

      Row {
        width: parent.width
        spacing: Style.space(6)

        Button {
          width: (parent.width - Style.space(6)) / 2
          bordered: true
          text: strings.t("hud.clear_all")
          onClicked: root.postJson("/hud/clear", {}, false)
        }

        Button {
          width: (parent.width - Style.space(6)) / 2
          bordered: true
          selected: true
          text: strings.t("nav.save")
          onClicked: {
            var ttlVal = root.parseNonNegInt(root.draftHudDefaultTtlText, 0)
            var payload = {
              hud_default_ttl: ttlVal,
              hud_interactive: root.draftHudInteractive
            }
            root.hudDefaultTtl = ttlVal
            root.hudInteractive = payload.hud_interactive
            root.postJson("/prefs", payload, false)
            root.activeView = "main"
          }
        }
      }
    }

    // ------------------------------------------------------------------
    // VIEW: tts ("Voice & TTS")
    // ------------------------------------------------------------------
    Column {
      id: ttsColumn
      visible: root.activeView === "tts"
      width: parent.width
      spacing: Style.space(8)

      Row {
        width: parent.width
        spacing: Style.space(8)

        Button {
          id: ttsBackBtn
          bordered: true
          text: strings.t("tts.back")
          fontSize: Style.font.caption
          horizontalPadding: Style.space(8)
          verticalPadding: Style.space(3)
          anchors.verticalCenter: parent.verticalCenter
          onClicked: root.activeView = "main"
        }

        Text {
          textFormat: Text.PlainText
          text: strings.t("tts.title")
          color: Commons.Color.popups.text
          font.family: Style.font.family
          font.pixelSize: Style.font.subtitle
          font.bold: true
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      PanelSeparator { width: parent.width }

      Text {
        textFormat: Text.PlainText
        text: strings.t("tts.backend")
        color: Commons.Color.muted
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        font.bold: true
      }

      Flow {
        width: parent.width
        spacing: Style.space(4)

        Repeater {
          model: [
            { id: "auto", key: "tts.backend.auto" },
            { id: "openai", key: "tts.backend.openai" },
            { id: "piper", key: "tts.backend.piper" },
            { id: "espeak", key: "tts.backend.espeak" },
            { id: "off", key: "tts.backend.off" }
          ]
          delegate: Button {
            required property var modelData
            bordered: true
            selected: root.draftTtsBackend === modelData.id
            text: strings.t(modelData.key)
            fontSize: Style.font.caption
            horizontalPadding: Style.space(8)
            verticalPadding: Style.space(3)
            onClicked: root.draftTtsBackend = modelData.id
          }
        }
      }

      Column {
        visible: root.draftTtsBackend === "auto" || root.draftTtsBackend === "openai"
        width: parent.width
        spacing: Style.space(6)

        Column {
          width: parent.width
          spacing: Style.space(2)
          Text {
            textFormat: Text.PlainText
            text: strings.t("tts.url")
            color: Commons.Color.muted
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
          }
          TextField {
            width: parent.width
            verticalPadding: Style.space(4)
            font.pixelSize: Style.font.caption
            foreground: Commons.Color.popups.text
            placeholderText: strings.t("tts.url.placeholder")
            text: root.draftTtsUrl
            onTextEdited: root.draftTtsUrl = text
          }
        }

        Row {
          width: parent.width
          spacing: Style.space(6)

          Column {
            width: (parent.width - Style.space(6)) / 2
            spacing: Style.space(2)
            Text {
              textFormat: Text.PlainText
              text: strings.t("tts.model")
              color: Commons.Color.muted
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
            }
            TextField {
              width: parent.width
              verticalPadding: Style.space(4)
              font.pixelSize: Style.font.caption
              foreground: Commons.Color.popups.text
              placeholderText: strings.t("tts.model.placeholder")
              text: root.draftTtsModel
              onTextEdited: root.draftTtsModel = text
            }
          }

          Column {
            width: (parent.width - Style.space(6)) / 2
            spacing: Style.space(2)
            Text {
              textFormat: Text.PlainText
              text: strings.t("tts.voice")
              color: Commons.Color.muted
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
            }
            TextField {
              width: parent.width
              verticalPadding: Style.space(4)
              font.pixelSize: Style.font.caption
              foreground: Commons.Color.popups.text
              placeholderText: strings.t("tts.voice.placeholder")
              text: root.draftTtsVoice
              onTextEdited: root.draftTtsVoice = text
            }
          }
        }
      }

      Row {
        width: parent.width
        height: Math.max(volLabel.implicitHeight, volMinusBtn.implicitHeight)
        spacing: Style.space(6)

        Text {
          id: volLabel
          textFormat: Text.PlainText
          text: strings.t("tts.volume")
          color: Commons.Color.popups.text
          font.family: Style.font.family
          font.pixelSize: Style.font.body
          anchors.verticalCenter: parent.verticalCenter
          width: parent.width - volMinusBtn.implicitWidth - volValueText.implicitWidth - volPlusBtn.implicitWidth - Style.space(18)
        }

        Button {
          id: volMinusBtn
          bordered: true
          text: "−"
          fontSize: Style.font.caption
          horizontalPadding: Style.space(8)
          verticalPadding: Style.space(2)
          anchors.verticalCenter: parent.verticalCenter
          onClicked: root.draftTtsVolume = root.clampVolume(root.draftTtsVolume - 0.05)
        }

        Text {
          id: volValueText
          textFormat: Text.PlainText
          text: Commons.I18n.formatNumber(Math.round(root.draftTtsVolume * 100)) + "%"
          color: Commons.Color.popups.text
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
          horizontalAlignment: Text.AlignHCenter
          width: Style.space(38)
          anchors.verticalCenter: parent.verticalCenter
        }

        Button {
          id: volPlusBtn
          bordered: true
          text: "+"
          fontSize: Style.font.caption
          horizontalPadding: Style.space(8)
          verticalPadding: Style.space(2)
          anchors.verticalCenter: parent.verticalCenter
          onClicked: root.draftTtsVolume = root.clampVolume(root.draftTtsVolume + 0.05)
        }
      }

      PanelSeparator { width: parent.width }

      Row {
        width: parent.width
        spacing: Style.space(6)

        Button {
          width: (parent.width - Style.space(6)) / 2
          bordered: true
          text: strings.t("tts.test")
          onClicked: root.postJson("/tts/test", root.ttsFormPayload(), false)
        }

        Button {
          width: (parent.width - Style.space(6)) / 2
          bordered: true
          selected: true
          text: strings.t("tts.save")
          onClicked: {
            var payload = root.ttsFormPayload()
            root.ttsBackend = payload.tts_backend
            root.ttsUrl = payload.tts_url
            root.ttsModel = payload.tts_model
            root.ttsVoice = payload.tts_voice
            root.ttsVolume = payload.tts_volume
            root.postJson("/prefs", payload, false)
            root.activeView = "main"
          }
        }
      }
    }

    // ------------------------------------------------------------------
    // VIEW: model ("Model & Endpoint")
    // ------------------------------------------------------------------
    Column {
      id: modelColumn
      visible: root.activeView === "model"
      width: parent.width
      spacing: Style.space(8)

      Row {
        width: parent.width
        spacing: Style.space(8)

        Button {
          bordered: true
          text: strings.t("nav.back")
          fontSize: Style.font.caption
          horizontalPadding: Style.space(8)
          verticalPadding: Style.space(3)
          anchors.verticalCenter: parent.verticalCenter
          onClicked: root.activeView = "main"
        }

        Text {
          textFormat: Text.PlainText
          text: strings.t("model.title")
          color: Commons.Color.popups.text
          font.family: Style.font.family
          font.pixelSize: Style.font.subtitle
          font.bold: true
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      PanelSeparator { width: parent.width }

      Text {
        textFormat: Text.PlainText
        text: strings.t("model.local_presets")
        color: Commons.Color.muted
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        font.bold: true
      }

      Column {
        width: parent.width
        spacing: Style.space(2)

        Repeater {
          model: root.models
          delegate: Row {
            required property var modelData
            width: parent.width
            spacing: Style.space(4)

            PopupMenuRow {
              width: parent.width - (dlBtn.visible ? dlBtn.implicitWidth + Style.space(4) : 0)
              checked: root.modelBackend === "local" && modelData.id === (root.localModelId || root.currentModel)
              opacity: modelData.available ? 1.0 : 0.6
              text: {
                var line = modelData.label
                if (modelData.speed_hint) line += " · " + modelData.speed_hint
                return line
              }
              onTriggered: {
                if (!modelData.available) return
                root.modelTestStatus = ""
                root.postJson("/model", { model_id: modelData.id }, false)
                root.activeView = "main"
              }
            }

            Button {
              id: dlBtn
              visible: !modelData.available
              bordered: true
              text: strings.t("models.unavailable")
              fontSize: Style.font.caption
              horizontalPadding: Style.space(6)
              verticalPadding: Style.space(2)
              anchors.verticalCenter: parent.verticalCenter
              onClicked: {
                if (root.bar) root.bar.run("xdg-terminal-exec -e milo setup model " + modelData.id)
                root.close()
              }
            }
          }
        }

        Text {
          visible: root.models.length === 0
          textFormat: Text.PlainText
          text: strings.t("models.empty")
          color: Commons.Color.muted
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
        }
      }

      PanelSeparator { width: parent.width }

      Text {
        textFormat: Text.PlainText
        text: strings.t("model.external_section")
        color: Commons.Color.muted
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        font.bold: true
      }

      Flow {
        width: parent.width
        spacing: Style.space(4)

        Repeater {
          model: [
            { labelKey: "model.chip.ollama", url: "http://127.0.0.1:11434/v1" },
            { labelKey: "model.chip.llama", url: "http://127.0.0.1:8080/v1" },
            { labelKey: "model.chip.custom", url: "https://api.openai.com/v1" }
          ]
          delegate: Button {
            required property var modelData
            bordered: true
            selected: root.draftModelApiUrl === modelData.url
            text: strings.t(modelData.labelKey)
            fontSize: Style.font.caption
            horizontalPadding: Style.space(7)
            verticalPadding: Style.space(3)
            onClicked: {
              root.draftModelApiUrl = modelData.url
              root.modelTestStatus = ""
            }
          }
        }
      }

      Column {
        width: parent.width
        spacing: Style.space(2)
        Text {
          textFormat: Text.PlainText
          text: strings.t("model.url")
          color: Commons.Color.muted
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
        }
        TextField {
          width: parent.width
          verticalPadding: Style.space(4)
          font.pixelSize: Style.font.caption
          foreground: Commons.Color.popups.text
          placeholderText: strings.t("model.url.placeholder")
          text: root.draftModelApiUrl
          onTextEdited: root.draftModelApiUrl = text
        }
      }

      Row {
        width: parent.width
        spacing: Style.space(6)

        Column {
          width: (parent.width - Style.space(6)) / 2
          spacing: Style.space(2)
          Text {
            textFormat: Text.PlainText
            text: strings.t("model.name")
            color: Commons.Color.muted
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
          }
          TextField {
            width: parent.width
            verticalPadding: Style.space(4)
            font.pixelSize: Style.font.caption
            foreground: Commons.Color.popups.text
            placeholderText: strings.t("model.name.placeholder")
            text: root.draftModelApiName
            onTextEdited: root.draftModelApiName = text
          }
        }

        Column {
          width: (parent.width - Style.space(6)) / 2
          spacing: Style.space(2)
          Row {
            width: parent.width
            Text {
              textFormat: Text.PlainText
              text: strings.t("model.key")
              color: Commons.Color.muted
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
              width: parent.width - (clearKeyBtn.visible ? clearKeyBtn.implicitWidth : 0)
            }
            Button {
              id: clearKeyBtn
              visible: root.modelHasApiKey && !root.draftClearModelKey
              bordered: false
              text: strings.t("model.key.clear")
              fontSize: Style.font.caption
              horizontalPadding: Style.space(4)
              verticalPadding: 0
              onClicked: {
                root.draftClearModelKey = true
                root.draftModelApiKey = ""
              }
            }
          }
          TextField {
            width: parent.width
            verticalPadding: Style.space(4)
            font.pixelSize: Style.font.caption
            foreground: Commons.Color.popups.text
            password: true
            placeholderText: (root.modelHasApiKey && !root.draftClearModelKey)
              ? strings.t("model.key.saved")
              : strings.t("model.key.placeholder")
            text: root.draftModelApiKey
            onTextEdited: {
              root.draftModelApiKey = text
              if (text.length > 0) root.draftClearModelKey = false
            }
          }
        }
      }

      Text {
        visible: root.modelTestStatus.length > 0
        width: parent.width
        wrapMode: Text.WordWrap
        textFormat: Text.PlainText
        text: root.modelTestStatus
        color: root.modelTestOk ? Commons.Color.accent : Commons.Color.warning
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
      }

      Row {
        width: parent.width
        spacing: Style.space(6)

        Button {
          width: (parent.width - Style.space(6)) / 2
          bordered: true
          enabled: !root.modelTesting
          text: root.modelTesting ? strings.t("model.testing") : strings.t("model.test")
          onClicked: {
            root.modelTesting = true
            root.modelTestStatus = ""
            root.postJsonWithCallback(
              "/model/test",
              {
                model_api_url: root.cleanLabel(root.draftModelApiUrl, 256),
                model_api_name: root.cleanLabel(root.draftModelApiName, 128),
                model_api_key: root.draftModelApiKey
              },
              6000,
              function(status, payload) {
                root.modelTesting = false
                if (payload && typeof payload === "object") {
                  root.modelTestOk = !!payload.ok
                  root.modelTestStatus = root.cleanLabel(payload.message || payload.error || "", 120)
                } else {
                  root.modelTestOk = false
                  root.modelTestStatus = "HTTP " + status
                }
              }
            )
          }
        }

        Button {
          width: (parent.width - Style.space(6)) / 2
          bordered: true
          selected: true
          text: strings.t("model.use_external")
          onClicked: {
            var payload = {
              model_backend: "external",
              model_api_url: root.cleanLabel(root.draftModelApiUrl, 256),
              model_api_name: root.cleanLabel(root.draftModelApiName, 128),
              clear_model_api_key: root.draftClearModelKey
            }
            if (root.draftModelApiKey.length > 0) {
              payload.model_api_key = root.draftModelApiKey
            }
            root.postJsonWithCallback("/model", payload, 4000, function(status, resp) {
              if (status >= 200 && status < 300 && resp) {
                root.applyStatusPayload(resp)
                root.activeView = "main"
              } else if (resp && resp.message) {
                root.modelTestOk = false
                root.modelTestStatus = root.cleanLabel(resp.message, 120)
              }
            })
          }
        }
      }
    }

    // ------------------------------------------------------------------
    // VIEW: doctor ("Milo Doctor")
    // ------------------------------------------------------------------
    Column {
      id: doctorColumn
      visible: root.activeView === "doctor"
      width: parent.width
      spacing: Style.space(8)

      Row {
        width: parent.width
        spacing: Style.space(8)

        Button {
          id: docBackBtn
          bordered: true
          text: strings.t("nav.back")
          fontSize: Style.font.caption
          horizontalPadding: Style.space(8)
          verticalPadding: Style.space(3)
          anchors.verticalCenter: parent.verticalCenter
          onClicked: root.activeView = "main"
        }

        Text {
          textFormat: Text.PlainText
          text: strings.t("doctor.title")
          color: Commons.Color.popups.text
          font.family: Style.font.family
          font.pixelSize: Style.font.subtitle
          font.bold: true
          anchors.verticalCenter: parent.verticalCenter
          width: parent.width - docBackBtn.implicitWidth - docRefreshBtn.implicitWidth - Style.space(16)
        }

        Button {
          id: docRefreshBtn
          bordered: true
          enabled: !root.doctorRunning
          text: strings.t("nav.refresh")
          fontSize: Style.font.caption
          horizontalPadding: Style.space(8)
          verticalPadding: Style.space(3)
          anchors.verticalCenter: parent.verticalCenter
          onClicked: root.runDoctor()
        }
      }

      PanelSeparator { width: parent.width }

      Text {
        visible: root.doctorRunning
        textFormat: Text.PlainText
        text: strings.t("doctor.running")
        color: Commons.Color.muted
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
      }

      Text {
        visible: !root.doctorRunning && root.doctorFailed
        width: parent.width
        wrapMode: Text.WordWrap
        textFormat: Text.PlainText
        text: strings.t("doctor.failed")
        color: Commons.Color.urgent
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
      }

      Text {
        visible: !root.doctorRunning && !root.doctorFailed && root.doctorGpuBackend.length > 0
        textFormat: Text.PlainText
        text: root.doctorRamGb > 0
          ? strings.t("doctor.summary").arg(root.doctorGpuBackend).arg(Commons.I18n.formatNumber(root.doctorRamGb, 1))
          : strings.t("doctor.summary_unknown_ram").arg(root.doctorGpuBackend)
        color: Commons.Color.muted
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        font.bold: true
      }

      Flickable {
        visible: root.doctorChecks.length > 0
        width: parent.width
        height: Math.min(doctorListCol.implicitHeight, Style.space(260))
        contentWidth: width
        contentHeight: doctorListCol.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds

        Column {
          id: doctorListCol
          width: parent.width
          spacing: Style.space(4)

          Repeater {
            model: root.doctorChecks
            delegate: Row {
              required property var modelData
              width: parent.width
              spacing: Style.space(6)

              Rectangle {
                width: Style.space(6)
                height: Style.space(6)
                radius: width / 2
                anchors.verticalCenter: parent.verticalCenter
                color: modelData.ok ? Commons.Color.accent : Commons.Color.warning
              }

              Text {
                id: chkName
                textFormat: Text.PlainText
                text: modelData.name
                color: Commons.Color.popups.text
                font.family: Style.font.family
                font.pixelSize: Style.font.caption
                font.bold: true
                width: Style.space(104)
                elide: Text.ElideRight
                anchors.verticalCenter: parent.verticalCenter
              }

              Text {
                textFormat: Text.PlainText
                text: modelData.detail
                color: Commons.Color.muted
                font.family: Style.font.family
                font.pixelSize: Style.font.caption
                elide: Text.ElideRight
                width: parent.width - chkName.width - Style.space(18)
                anchors.verticalCenter: parent.verticalCenter
              }
            }
          }
        }
      }
    }
  }
}
