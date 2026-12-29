package dev.wolklaw.androidbox.helper;

import android.inputmethodservice.InputMethodService;
import android.view.View;
import android.view.inputmethod.InputConnection;

/** A keyboard that shows nothing. Androidbox switches to it for a moment to put text into the focused field. */
public class TypeService extends InputMethodService {
    // The receiver runs in the same process and needs to reach whichever copy Android is currently using
    private static volatile TypeService current;

    @Override
    public void onCreate() {
        super.onCreate();
        current = this;
    }

    @Override
    public void onDestroy() {
        if (current == this) {
            current = null;
        }
        super.onDestroy();
    }

    @Override
    public boolean onEvaluateInputViewShown() {
        return false;
    }

    @Override
    public boolean onEvaluateFullscreenMode() {
        return false;
    }

    @Override
    public View onCreateInputView() {
        return null;
    }

    /** Types the text into the focused field. False when no field is focused or this isn't the active keyboard. */
    static boolean type(String text) {
        TypeService service = current;
        if (service == null) {
            return false;
        }
        InputConnection connection = service.getCurrentInputConnection();
        if (connection == null) {
            return false;
        }
        return connection.commitText(text, 1);
    }
}
