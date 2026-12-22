"""Correctif latence pour TransportManager.kt (a lancer avant la compilation).
Usage : python3 patch_latency.py <dossier_du_projet>
"""
import pathlib
import sys

root = pathlib.Path(sys.argv[1])
files = list(root.rglob("TransportManager.kt"))
if not files:
    sys.exit("TransportManager.kt introuvable")
f = files[0]
s = f.read_text(encoding="utf-8")

start = s.find("    fun sendMouseMove(dx: Int, dy: Int) {")
end = s.find('    @SuppressLint("MissingPermission")\n    private fun sendHidState')
if start < 0 or end < 0 or end < start:
    sys.exit("Motifs non trouves : le code a change")
old = s[start:end]

i = old.find("    private fun sendRawLine(line: String) {")
if i < 0:
    sys.exit("sendRawLine non trouve")
old_send = old[i:]
head = "    private fun sendRawLine(line: String) {\n        if (_connectionState.value !is ConnectionState.Connected) return\n        scope.launch {\n"
if not old_send.startswith(head):
    sys.exit("Forme de sendRawLine inattendue")
body = old_send[len(head):].replace("return@launch", "return")
write_line = "    private fun writeLine(line: String) {\n        run {\n" + body

new = r'''    // ---- Correctif latence : envoi ordonne + fusion des mouvements de souris ----
    private val sendChannel = kotlinx.coroutines.channels.Channel<String>(kotlinx.coroutines.channels.Channel.UNLIMITED)
    private val mouseDx = java.util.concurrent.atomic.AtomicInteger(0)
    private val mouseDy = java.util.concurrent.atomic.AtomicInteger(0)
    private val mouseScroll = java.util.concurrent.atomic.AtomicInteger(0)
    private val mousePackets = java.util.concurrent.atomic.AtomicLong(0L)
    private var mouseFlushJob: Job? = null
    private var senderJob: Job? = null

    private fun ensureSender() {
        if (senderJob?.isActive == true) return
        senderJob = scope.launch {
            for (queued in sendChannel) writeLine(queued)
        }
    }

    fun sendMouseMove(dx: Int, dy: Int) {
        if (dx == 0 && dy == 0) return
        mouseDx.addAndGet(dx)
        mouseDy.addAndGet(dy)
        ensureMouseFlusher()
    }

    fun sendMouseScroll(dy: Int) {
        if (dy == 0) return
        mouseScroll.addAndGet(dy)
        ensureMouseFlusher()
    }

    private fun ensureMouseFlusher() {
        if (mouseFlushJob?.isActive == true) return
        mouseFlushJob = scope.launch {
            var idle = 0
            while (isActive && idle < 250) {
                delay(8L)
                val dx = mouseDx.getAndSet(0)
                val dy = mouseDy.getAndSet(0)
                val sc = mouseScroll.getAndSet(0)
                if (dx == 0 && dy == 0 && sc == 0) {
                    idle++
                    continue
                }
                idle = 0
                if (_connectionState.value !is ConnectionState.Connected) continue
                ensureSender()
                if (dx != 0 || dy != 0) {
                    sendChannel.trySend("{\"type\":\"mouse_move\",\"dx\":$dx,\"dy\":$dy}\n")
                }
                if (sc != 0) {
                    sendChannel.trySend("{\"type\":\"mouse_scroll\",\"dy\":$sc}\n")
                }
                if (mousePackets.incrementAndGet() % 20L == 0L) {
                    _packetsSent.value += 20L
                    _lastPacketPreview.value = "SOURIS ($dx, $dy)"
                }
            }
        }
    }

    private fun sendRawLine(line: String) {
        if (_connectionState.value !is ConnectionState.Connected) return
        ensureSender()
        sendChannel.trySend(line)
    }

''' + write_line

s = s[:start] + new + s[end:]
f.write_text(s, encoding="utf-8")
print("Patch latence applique sur", f)
