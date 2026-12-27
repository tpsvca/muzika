package lt.a777.muzika.sources

import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.Base64
import java.util.zip.CRC32
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.ln
import kotlin.math.max
import kotlin.math.sin

/**
 * The fingerprint Shazam takes instead of sound: where the loudest points of
 * the spectrum are, over time. The recording cannot be rebuilt from it.
 *
 * Ported to Kotlin from SongRec (marin-m, GPL-3.0-or-later) by way of
 * Audile's copy (Aleksey Saenko, GPL-3.0-or-later), so that building Muzika
 * needs no Rust and no NDK. ShazamSignatureTest holds it to what the original
 * produces.
 *
 * https://github.com/marin-m/SongRec · https://github.com/AudileTeam/Audile
 */
object ShazamSignature {
    const val RATE = 16_000
    private const val WINDOW = 2048
    private const val BINS = 1025

    class Peak(val pass: Int, val magnitude: Int, val bin: Int)

    /** 16 kHz mono samples to the data: URI Shazam expects. */
    fun uri(samples: ShortArray): String = "data:audio/vnd.shazam.sig;base64," +
        Base64.getEncoder().encodeToString(encode(peaks(samples), samples.size))

    // -------------------------------------------------------------- spectrum

    private val hanning = FloatArray(WINDOW) {
        (0.5 * (1 - cos(2 * PI * (it + 1) / (WINDOW + 1)))).toFloat()
    }
    private val cosines = DoubleArray(WINDOW / 2) { cos(2 * PI * it / WINDOW) }
    private val sines = DoubleArray(WINDOW / 2) { -sin(2 * PI * it / WINDOW) }
    private val reversed = IntArray(WINDOW) { Integer.reverse(it) ushr (32 - 11) }

    /** In-place radix-2 FFT of [WINDOW] points; [re] and [im] come in bit-reversed order. */
    private fun fft(re: DoubleArray, im: DoubleArray) {
        var size = 2
        while (size <= WINDOW) {
            val half = size / 2
            val step = WINDOW / size
            var start = 0
            while (start < WINDOW) {
                for (k in 0 until half) {
                    val c = cosines[k * step]
                    val s = sines[k * step]
                    val a = start + k
                    val b = a + half
                    val tr = re[b] * c - im[b] * s
                    val ti = re[b] * s + im[b] * c
                    re[b] = re[a] - tr; im[b] = im[a] - ti
                    re[a] += tr; im[a] += ti
                }
                start += size
            }
            size *= 2
        }
    }

    // ----------------------------------------------------------------- peaks

    private val NEIGHBOURS = intArrayOf(-10, -7, -4, -3, 1, 2, 5, 8)
    private val OTHER_PASSES =
        intArrayOf(-53, -45, 165, 172, 179, 186, 193, 200, 214, 221, 228, 235, 242, 249)

    /** The peaks in four frequency bands: 250-520, -1450, -3500 and -5500 Hz. */
    fun peaks(samples: ShortArray): List<List<Peak>> {
        val bands = List(4) { mutableListOf<Peak>() }
        val ring = ShortArray(WINDOW)
        val outputs = Array(256) { FloatArray(BINS) }
        val spread = Array(256) { FloatArray(BINS) }
        val re = DoubleArray(WINDOW)
        val im = DoubleArray(WINDOW)

        for (pass in 0 until samples.size / 128) {
            System.arraycopy(samples, pass * 128, ring, (pass * 128) and (WINDOW - 1), 128)
            val oldest = ((pass + 1) * 128) and (WINDOW - 1)
            for (i in 0 until WINDOW) {
                val from = reversed[i]
                re[i] = (ring[(from + oldest) and (WINDOW - 1)] * hanning[from]).toDouble()
                im[i] = 0.0
            }
            fft(re, im)
            val now = outputs[pass and 255]
            for (i in 0 until BINS) {
                now[i] = max((re[i] * re[i] + im[i] * im[i]) / (1 shl 17), 1e-10).toFloat()
            }

            val wide = spread[pass and 255]
            System.arraycopy(now, 0, wide, 0, BINS)
            for (i in 0..1022) wide[i] = max(wide[i], max(wide[i + 1], wide[i + 2]))
            for (back in intArrayOf(1, 3, 6)) {
                val former = spread[(pass - back) and 255]
                for (i in 0 until BINS) former[i] = max(former[i], wide[i])
            }
            if (pass + 1 >= 46) find(outputs, spread, pass + 1, bands)
        }
        return bands
    }

    private fun level(value: Float): Float = max(ln(value), 1f / 64) * 1477.3f + 6144f

    private fun find(outputs: Array<FloatArray>, spread: Array<FloatArray>, done: Int,
                     bands: List<MutableList<Peak>>) {
        val at46 = outputs[(done - 46) and 255]
        val at49 = spread[(done - 49) and 255]
        for (bin in 10..1014) {
            val value = at46[bin]
            if (value < 1f / 64 || value < at49[bin - 1]) continue
            var highest = 0f
            for (offset in NEIGHBOURS) highest = max(highest, at49[bin + offset])
            if (value <= highest) continue
            for (offset in OTHER_PASSES) {
                highest = max(highest, spread[(done + offset) and 255][bin - 1])
            }
            if (value <= highest) continue

            val here = level(value)
            val before = level(at46[bin - 1])
            val after = level(at46[bin + 1])
            val shift = ((after - before) * 32 / (here * 2 - before - after)).toInt()
            val exact = (bin * 64 + shift) and 0xffff
            val band = when ((exact * (RATE / 2f / 1024 / 64)).toInt()) {
                in 250..519 -> 0
                in 520..1449 -> 1
                in 1450..3499 -> 2
                in 3500..5500 -> 3
                else -> continue
            }
            bands[band].add(Peak(done - 46, here.toInt().coerceIn(0, 0xffff), exact))
        }
    }

    // ---------------------------------------------------------------- binary

    private fun ByteArrayOutputStream.int(value: Int) {
        for (shift in 0..24 step 8) write(value ushr shift)
    }

    private fun ByteArrayOutputStream.short(value: Int) { write(value); write(value ushr 8) }

    internal fun encode(bands: List<List<Peak>>, sampleCount: Int): ByteArray {
        val body = ByteArrayOutputStream()
        bands.forEachIndexed { band, peaks ->
            if (peaks.isEmpty()) return@forEachIndexed
            val out = ByteArrayOutputStream()
            var pass = 0
            for (peak in peaks) {
                if (peak.pass - pass >= 255) {
                    out.write(0xff); out.int(peak.pass); pass = peak.pass
                }
                out.write(peak.pass - pass)
                out.short(peak.magnitude)
                out.short(peak.bin)
                pass = peak.pass
            }
            body.int(0x60030040 + band)
            body.int(out.size())
            body.write(out.toByteArray())
            repeat((4 - out.size() % 4) % 4) { body.write(0) }
        }
        val length = body.size() + 8
        val buffer = ByteBuffer.allocate(48 + length).order(ByteOrder.LITTLE_ENDIAN)
        buffer.putInt(0xcafe2580.toInt()).putInt(0).putInt(length).putInt(0x94119c00.toInt())
        repeat(3) { buffer.putInt(0) }
        buffer.putInt(3 shl 27)                             // 16 kHz
        repeat(2) { buffer.putInt(0) }
        buffer.putInt(sampleCount + (RATE * 0.24f).toInt())
        buffer.putInt((15 shl 19) + 0x40000)
        buffer.putInt(0x40000000).putInt(length)
        buffer.put(body.toByteArray())
        val bytes = buffer.array()
        val crc = CRC32().apply { update(bytes, 8, bytes.size - 8) }
        buffer.putInt(4, crc.value.toInt())
        return bytes
    }
}
