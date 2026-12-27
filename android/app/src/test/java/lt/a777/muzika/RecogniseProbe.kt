package lt.a777.muzika

import lt.a777.muzika.sources.Recognise
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder

/** Asks the real Shazam, once: MUZIKA_PCM=/path/to/16k-mono-s16le.pcm ./gradlew … --tests '*RecogniseProbe' */
class RecogniseProbe {
    @Test fun ask() {
        val path = System.getenv("MUZIKA_PCM")
        assumeTrue(path != null)
        val bytes = File(path!!).readBytes()
        val samples = ShortArray(bytes.size / 2)
        ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer().get(samples)
        println("probe: ${Recognise.shazam(samples)}")
    }
}
