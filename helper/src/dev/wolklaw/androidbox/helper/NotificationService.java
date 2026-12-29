package dev.wolklaw.androidbox.helper;

import android.app.Notification;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.service.notification.NotificationListenerService;
import android.service.notification.StatusBarNotification;
import android.util.Log;

import org.json.JSONException;
import org.json.JSONObject;

/** Writes each notification that is worth showing as one JSON line to the log, where Androidbox reads it. */
public class NotificationService extends NotificationListenerService {
    static final String TAG = "AndroidboxNotify";
    private static final int LIMIT = 500;
    // NotificationManager.IMPORTANCE_DEFAULT: makes a sound, which is what "worth showing" means
    private static final int IMPORTANCE_DEFAULT = 3;

    @Override
    public void onNotificationPosted(StatusBarNotification posted) {
        try {
            JSONObject line = describe(posted);
            if (line != null) {
                Log.i(TAG, line.toString());
            }
        } catch (RuntimeException | JSONException ignored) {
            // One odd notification mustn't stop the listener
        }
    }

    private JSONObject describe(StatusBarNotification posted) throws JSONException {
        if (posted.getPackageName().equals(getPackageName())) {
            return null;
        }
        Notification notification = posted.getNotification();
        // Media players, downloads and other foreground services keep a notification up for as long as they run
        int ongoing = Notification.FLAG_ONGOING_EVENT | Notification.FLAG_FOREGROUND_SERVICE
                | Notification.FLAG_GROUP_SUMMARY;
        if ((notification.flags & ongoing) != 0 || silent(posted, notification)) {
            return null;
        }
        Bundle extras = notification.extras;
        String title = text(extras, Notification.EXTRA_TITLE);
        String body = text(extras, Notification.EXTRA_BIG_TEXT);
        if (body.isEmpty()) {
            body = text(extras, Notification.EXTRA_TEXT);
        }
        if (title.isEmpty() && body.isEmpty()) {
            return null;
        }
        JSONObject line = new JSONObject();
        line.put("package", posted.getPackageName());
        line.put("app", label(posted.getPackageName()));
        line.put("title", title);
        line.put("text", body);
        line.put("time", posted.getPostTime());
        return line;
    }

    private boolean silent(StatusBarNotification posted, Notification notification) {
        if (Build.VERSION.SDK_INT >= 24) {
            RankingMap ranking = getCurrentRanking();
            Ranking found = new Ranking();
            if (ranking != null && ranking.getRanking(posted.getKey(), found)) {
                return found.getImportance() < IMPORTANCE_DEFAULT;
            }
        }
        return notification.priority < Notification.PRIORITY_DEFAULT;
    }

    private static String text(Bundle extras, String key) {
        CharSequence value = extras == null ? null : extras.getCharSequence(key);
        if (value == null) {
            return "";
        }
        String text = value.toString().trim();
        return text.length() > LIMIT ? text.substring(0, LIMIT) : text;
    }

    private String label(String name) {
        try {
            PackageManager packages = getPackageManager();
            return packages.getApplicationLabel(packages.getApplicationInfo(name, 0)).toString();
        } catch (PackageManager.NameNotFoundException | RuntimeException error) {
            return name;
        }
    }
}
