package dev.wolklaw.androidbox.helper;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.util.Base64;

import java.nio.charset.Charset;

/** Takes the text Androidbox sends (base64 of UTF-8, so no quoting can break it) and types it. */
public class TypeReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        String encoded = intent.getStringExtra("b64");
        boolean typed = false;
        if (encoded != null) {
            try {
                String text = new String(Base64.decode(encoded, Base64.DEFAULT), Charset.forName("UTF-8"));
                typed = TypeService.type(text);
            } catch (IllegalArgumentException ignored) {
                // Not valid base64: nothing to type
            }
        }
        // Androidbox reads this from the "Broadcast completed: result=" line, 1 meaning the text went in
        if (isOrderedBroadcast()) {
            setResultCode(typed ? 1 : 0);
        }
    }
}
