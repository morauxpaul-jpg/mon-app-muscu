package com.muscutracker.fit

import android.content.Intent
import android.net.Uri
import android.os.Build
import androidx.activity.result.ActivityResult
import com.getcapacitor.JSArray
import com.getcapacitor.JSObject
import com.getcapacitor.Plugin
import com.getcapacitor.PluginCall
import com.getcapacitor.PluginMethod
import com.getcapacitor.annotation.ActivityCallback
import com.getcapacitor.annotation.CapacitorPlugin
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

/**
 * Pont entre la page Santé (pwa/static/js/sante.js) et Santé Connect, le
 * carnet de santé d'Android où Samsung Health et les autres rangent ce que
 * mesure la montre. Lecture seule : l'app ne demande aucun droit d'écriture.
 *
 * Toute la lecture est dans LecteurSante, jamais chargé avant Android 8 : la
 * bibliothèque de Google exige cette version, l'app s'installe dès Android 6.
 *
 * Méthodes, telles que le JavaScript les voit :
 *   etat()              → { dispo: "ok" | "installer" | "non", accordees: [...] }
 *   demander({ poids }) → { dispo, accordees }
 *   lire({ jours, poids }) → { pas, exercices, pesees }
 *   ouvrir()            → Santé Connect, ou sa page d'installation
 *   retirer()           → rend toutes les autorisations
 */
@CapacitorPlugin(name = "Sante")
class SantePlugin : Plugin() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    private fun dispo(): String =
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) "non" else LecteurSante.dispo(context)

    /** Lance [bloc] hors du fil d'affichage ; toute erreur revient au JavaScript. */
    private fun enFond(call: PluginCall, bloc: suspend () -> Unit) {
        scope.launch {
            try {
                bloc()
            } catch (e: Exception) {
                call.reject(e.message ?: "erreur", e)
            }
        }
    }

    private suspend fun repondreEtat(call: PluginCall) {
        val d = dispo()
        val accordees = JSArray()
        if (d == "ok") LecteurSante(context).accordees().forEach { accordees.put(it) }
        call.resolve(JSObject().put("dispo", d).put("accordees", accordees))
    }

    @PluginMethod
    fun etat(call: PluginCall) = enFond(call) { repondreEtat(call) }

    @PluginMethod
    fun demander(call: PluginCall) {
        if (dispo() != "ok") {
            enFond(call) { repondreEtat(call) }
            return
        }
        try {
            // La fenêtre d'Android fait passer l'app en arrière-plan : sans
            // ceci, un compte gratuit pouvait revenir sur une pub plein écran.
            MainApplication.sansPubAuRetour = true
            val poids = call.getBoolean("poids", false) == true
            startActivityForResult(call, LecteurSante.demande(context, poids), "autorisationsRendues")
        } catch (e: Exception) {
            MainApplication.sansPubAuRetour = false
            call.reject(e.message ?: "erreur", e)
        }
    }

    @ActivityCallback
    private fun autorisationsRendues(call: PluginCall?, @Suppress("UNUSED_PARAMETER") result: ActivityResult) {
        // Le résultat ne dit pas tout (autorisations déjà données) : on relit.
        if (call != null) enFond(call) { repondreEtat(call) }
    }

    @PluginMethod
    fun lire(call: PluginCall) {
        if (dispo() != "ok") {
            call.reject("Santé Connect indisponible")
            return
        }
        val jours = (call.getInt("jours", 30) ?: 30).coerceIn(1, 30)
        val poids = call.getBoolean("poids", false) == true
        enFond(call) { call.resolve(LecteurSante(context).lire(jours, poids)) }
    }

    @PluginMethod
    fun ouvrir(call: PluginCall) {
        try {
            MainApplication.sansPubAuRetour = true
            activity.startActivity(
                if (dispo() == "ok") LecteurSante.reglages()
                else Intent(Intent.ACTION_VIEW, Uri.parse(PAGE_PLAY_STORE))
            )
            call.resolve()
        } catch (e: Exception) {
            MainApplication.sansPubAuRetour = false
            call.reject(e.message ?: "erreur", e)
        }
    }

    @PluginMethod
    fun retirer(call: PluginCall) = enFond(call) {
        if (dispo() == "ok") LecteurSante(context).retirer()
        call.resolve()
    }

    override fun handleOnDestroy() {
        scope.cancel()
        super.handleOnDestroy()
    }

    companion object {
        private const val PAGE_PLAY_STORE =
            "https://play.google.com/store/apps/details?id=com.google.android.apps.healthdata"
    }
}
