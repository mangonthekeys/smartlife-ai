package org.smartlifeai.receiver

import android.app.Activity
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.text.InputType
import android.view.ViewGroup
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import com.hoho.android.usbserial.driver.UsbSerialPort
import com.hoho.android.usbserial.driver.UsbSerialProber
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.nio.charset.StandardCharsets
import java.util.concurrent.Executors
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

class MainActivity : Activity() {
    private lateinit var usbManager: UsbManager
    private lateinit var endpointInput: EditText
    private lateinit var tokenInput: EditText
    private lateinit var statusView: TextView
    private lateinit var outputView: TextView
    private lateinit var connectButton: Button
    private val readerExecutor = Executors.newSingleThreadExecutor()
    private val uploadExecutor = Executors.newSingleThreadExecutor()
    private val pendingEvents = LinkedBlockingQueue<String>(32)
    private var serialPort: UsbSerialPort? = null
    private var usbConnection: android.hardware.usb.UsbDeviceConnection? = null
    @Volatile private var reading = false
    @Volatile private var uploadWorkerStarted = false
    private var serverBaseUrl = ""
    private var serverToken = ""

    private val permissionAction by lazy { "$packageName.USB_PERMISSION" }
    private val usbPermissionReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            if (intent.action != permissionAction) return
            val device = if (Build.VERSION.SDK_INT >= 33) {
                intent.getParcelableExtra(UsbManager.EXTRA_DEVICE, UsbDevice::class.java)
            } else {
                @Suppress("DEPRECATION")
                intent.getParcelableExtra(UsbManager.EXTRA_DEVICE)
            }
            if (intent.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false) &&
                device != null
            ) {
                openDevice(device)
            } else {
                showStatus("USB permission was not granted")
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        usbManager = getSystemService(Context.USB_SERVICE) as UsbManager
        buildScreen()
        endpointInput.setText(
            getPreferences(MODE_PRIVATE).getString("server_base_url", "")
        )
        val filter = IntentFilter(permissionAction)
        if (Build.VERSION.SDK_INT >= 33) {
            registerReceiver(usbPermissionReceiver, filter, RECEIVER_NOT_EXPORTED)
        } else {
            @Suppress("DEPRECATION")
            registerReceiver(usbPermissionReceiver, filter)
        }
    }

    private fun buildScreen() {
        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(24, 24, 24, 24)
        }
        endpointInput = EditText(this).apply {
            hint = "HTTPS server URL (for example https://server.example)"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
        }
        tokenInput = EditText(this).apply {
            hint = "Server API token"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
        }
        connectButton = Button(this).apply {
            text = "Connect USB receiver"
            setOnClickListener {
                if (reading) stopReading() else connectReceiver()
            }
        }
        statusView = TextView(this).apply { text = "Enter the HTTPS server URL and API token." }
        outputView = TextView(this).apply { textSize = 13f }
        val logScroll = ScrollView(this).apply {
            addView(outputView)
        }
        content.addView(endpointInput, matchWidth())
        content.addView(tokenInput, matchWidth())
        content.addView(connectButton, matchWidth())
        content.addView(statusView, matchWidth())
        content.addView(logScroll, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f
        ))
        setContentView(content)
    }

    private fun matchWidth() = LinearLayout.LayoutParams(
        ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
    )

    private fun connectReceiver() {
        val base = endpointInput.text.toString().trim().trimEnd('/')
        val uri = Uri.parse(base)
        val token = tokenInput.text.toString().trim()
        if (uri.scheme != "https" || uri.host.isNullOrBlank()) {
            showStatus("Use a valid HTTPS server URL")
            return
        }
        if (token.isBlank()) {
            showStatus("Enter the server API token")
            return
        }
        serverBaseUrl = base
        serverToken = token
        getPreferences(MODE_PRIVATE).edit().putString("server_base_url", base).apply()

        val driver = UsbSerialProber.getDefaultProber()
            .findAllDrivers(usbManager)
            .firstOrNull()
        if (driver == null) {
            showStatus("No supported USB serial device found; connect the ESP32 with OTG")
            return
        }
        if (usbManager.hasPermission(driver.device)) {
            openDevice(driver.device)
        } else {
            val permissionIntent = PendingIntent.getBroadcast(
                this,
                0,
                Intent(permissionAction).setPackage(packageName),
                PendingIntent.FLAG_IMMUTABLE
            )
            usbManager.requestPermission(driver.device, permissionIntent)
            showStatus("Approve the USB permission prompt")
        }
    }

    private fun openDevice(device: UsbDevice) {
        val driver = UsbSerialProber.getDefaultProber()
            .findAllDrivers(usbManager)
            .firstOrNull { it.device.deviceId == device.deviceId }
        if (driver == null || driver.ports.isEmpty()) {
            showStatus("No supported serial port on this USB device")
            return
        }

        try {
            val connection = usbManager.openDevice(device)
                ?: throw IllegalStateException("Could not open USB device")
            try {
                val port = driver.ports.first()
                port.open(connection)
                port.setParameters(115200, 8, UsbSerialPort.STOPBITS_1, UsbSerialPort.PARITY_NONE)
                usbConnection = connection
                serialPort = port
                reading = true
                connectButton.text = "Disconnect"
                showStatus("USB connected at 115200 baud; forwarding received events")
                startUploadWorker()
                readerExecutor.execute { readSerialLines(port) }
            } catch (error: Exception) {
                connection.close()
                throw error
            }
        } catch (error: Exception) {
            showStatus("USB connection failed: ${error.message ?: "unknown error"}")
        }
    }

    private fun startUploadWorker() {
        if (uploadWorkerStarted) return
        uploadWorkerStarted = true
        uploadExecutor.execute {
            while (!Thread.currentThread().isInterrupted) {
                val line = pendingEvents.poll(1, TimeUnit.SECONDS) ?: continue
                var delivered = false
                var attempt = 0
                while (!delivered && !Thread.currentThread().isInterrupted) {
                    try {
                        postEvent(line)
                        delivered = true
                    } catch (error: Exception) {
                        showStatus("Server upload failed; retrying: ${error.message}")
                        val backoffMs = when (attempt.coerceAtMost(5)) {
                            0 -> 1000L
                            1 -> 2000L
                            2 -> 4000L
                            3 -> 8000L
                            4 -> 16000L
                            else -> 30000L
                        }
                        try {
                            Thread.sleep(backoffMs)
                        } catch (_: InterruptedException) {
                            Thread.currentThread().interrupt()
                            break
                        }
                        attempt++
                    }
                }
                if (delivered) showStatus("Event forwarded to server")
            }
        }
    }

    private fun readSerialLines(port: UsbSerialPort) {
        val bytes = ByteArray(256)
        val lineBuffer = StringBuilder()
        try {
            while (reading) {
                val count = port.read(bytes, 1000)
                if (count <= 0) continue
                lineBuffer.append(String(bytes, 0, count, StandardCharsets.UTF_8))
                var newline = lineBuffer.indexOf("\n")
                while (newline >= 0) {
                    val line = lineBuffer.substring(0, newline).trim()
                    lineBuffer.delete(0, newline + 1)
                    if (line.isNotEmpty()) handleSerialLine(line)
                    newline = lineBuffer.indexOf("\n")
                }
                if (lineBuffer.length > 2048) {
                    lineBuffer.setLength(0)
                    showStatus("Discarded an oversized serial line")
                }
            }
        } catch (error: Exception) {
            if (reading) showStatus("USB read failed: ${error.message ?: "unknown error"}")
        } finally {
            stopReading()
        }
    }

    private fun handleSerialLine(line: String) {
        try {
            val event = JSONObject(line)
            if (!event.has("receiver_id") || !event.has("packet")) {
                appendOutput("Receiver: $line")
                return
            }
            if (!pendingEvents.offer(event.toString())) {
                showStatus("Upload queue full; event was not queued")
                return
            }
            appendOutput(line)
        } catch (_: org.json.JSONException) {
            appendOutput("Receiver: $line")
        }
    }

    private fun postEvent(event: String) {
        val connection = URL("$serverBaseUrl/api/receiver").openConnection() as HttpURLConnection
        try {
            connection.requestMethod = "POST"
            connection.connectTimeout = 5000
            connection.readTimeout = 5000
            connection.doOutput = true
            connection.setRequestProperty("Authorization", "Bearer $serverToken")
            connection.setRequestProperty("Content-Type", "application/json")
            connection.outputStream.use {
                it.write(event.toByteArray(StandardCharsets.UTF_8))
            }
            val status = connection.responseCode
            if (status !in 200..299) {
                throw IllegalStateException("HTTP $status")
            }
        } finally {
            connection.disconnect()
        }
    }

    private fun appendOutput(line: String) {
        runOnUiThread {
            outputView.append(line + "\n")
            if (outputView.lineCount > 300) {
                outputView.text = outputView.text.split('\n').takeLast(200).joinToString("\n")
            }
        }
    }

    private fun showStatus(message: String) {
        runOnUiThread { statusView.text = message }
    }

    private fun stopReading() {
        reading = false
        try {
            serialPort?.close()
            usbConnection?.close()
        } catch (error: Exception) {
            showStatus("USB disconnect failed: ${error.message ?: "unknown error"}")
        } finally {
            serialPort = null
            usbConnection = null
            runOnUiThread {
                connectButton.text = "Connect USB receiver"
            }
        }
    }

    override fun onDestroy() {
        stopReading()
        unregisterReceiver(usbPermissionReceiver)
        readerExecutor.shutdownNow()
        uploadExecutor.shutdownNow()
        super.onDestroy()
    }
}
