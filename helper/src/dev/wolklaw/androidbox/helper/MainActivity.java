package dev.wolklaw.androidbox.helper;

import android.app.Activity;
import android.os.Bundle;
import android.util.TypedValue;
import android.widget.ScrollView;
import android.widget.TextView;

/** Says what this app is, for anyone who finds it in the app list. */
public class MainActivity extends Activity {
    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        TextView text = new TextView(this);
        text.setText("Androidbox helper\n\n"
                + "A small app that Androidbox on your PC installs when you ask it to. It needs no internet.\n\n"
                + "Typing: it is a keyboard with no keys. Androidbox switches to it for a moment to type text "
                + "that Android's own shell can't, such as Persian, Arabic, Chinese or emoji, then switches "
                + "back to your keyboard.\n\n"
                + "Notifications: if you turn it on in Androidbox, it passes each notification's app, title and "
                + "text to your PC, where Androidbox shows it. It skips its own, ongoing and silent ones.\n\n"
                + "Remove it from Androidbox's settings for this instance, or uninstall it like any app.");
        text.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        int pad = (int) (24 * getResources().getDisplayMetrics().density);
        // Android 15 draws apps under the status bar, so leave room above the text
        text.setPadding(pad, pad * 3, pad, pad);
        ScrollView scroll = new ScrollView(this);
        scroll.addView(text);
        setContentView(scroll);
    }
}
