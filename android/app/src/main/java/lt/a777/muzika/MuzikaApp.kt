package lt.a777.muzika

import android.app.Activity
import android.app.Application
import android.os.Bundle
import lt.a777.muzika.data.Prefs
import lt.a777.muzika.data.SplitStore
import lt.a777.muzika.data.Store
import lt.a777.muzika.player.HandoffJob
import lt.a777.muzika.player.MuzikaPlayer
import lt.a777.muzika.sources.Innertube
import lt.a777.muzika.sources.NpeDownloader
import org.schabi.newpipe.extractor.NewPipe
import org.schabi.newpipe.extractor.localization.Localization

class MuzikaApp : Application() {
    override fun onCreate() {
        super.onCreate()
        instance = this
        NewPipe.init(NpeDownloader, Localization("en", "US"))
        Prefs.open(this)
        Store.open(this)
        // Resolves the visitor id off the main thread, once, so no search
        // ever blocks on it.
        Innertube.warmUp()
        HandoffJob.schedule(this)
        // The audio cache from the start, not only once a player exists: a
        // search warms the first results' streams into it straight away.
        runCatching { lt.a777.muzika.player.AudioCache.open(this) }
        // Songs inside long videos: the queue follows them like the saved
        // lists do, and the shared file is watched while the app is in front.
        SplitStore.onChanged = { videoId, entry -> MuzikaPlayer.applySplits(videoId, entry) }
        SplitStore.open(this)
        registerActivityLifecycleCallbacks(object : ActivityLifecycleCallbacks {
            override fun onActivityResumed(activity: Activity) = SplitStore.resume()
            override fun onActivityPaused(activity: Activity) = SplitStore.pause()
            override fun onActivityCreated(activity: Activity, state: Bundle?) {}
            override fun onActivityStarted(activity: Activity) {}
            override fun onActivityStopped(activity: Activity) {}
            override fun onActivitySaveInstanceState(activity: Activity, state: Bundle) {}
            override fun onActivityDestroyed(activity: Activity) {}
        })
    }

    companion object {
        lateinit var instance: MuzikaApp
            private set
    }
}
