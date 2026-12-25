package com.muscutracker.fit;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;

/**
 * Santé Connect affiche un lien « Lire la politique de confidentialité » dans
 * sa fenêtre d'autorisation, et refuse d'ouvrir la fenêtre si l'app ne sait
 * pas y répondre. Cette activité ouvre la page du site, puis disparaît.
 */
public class ConfidentialiteActivity extends Activity {

    private static final String PAGE =
            "https://muscu-tracker.up.railway.app/confidentialite#sante";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(PAGE)));
        } catch (Exception e) {
            // Pas de navigateur : rien à montrer.
        }
        finish();
    }
}
