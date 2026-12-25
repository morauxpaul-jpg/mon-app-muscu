package com.muscutracker.fit

import android.content.Context
import android.content.Intent
import android.os.Build
import androidx.annotation.RequiresApi
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.PermissionController
import androidx.health.connect.client.permission.HealthPermission
import androidx.health.connect.client.records.DistanceRecord
import androidx.health.connect.client.records.ExerciseSessionRecord
import androidx.health.connect.client.records.HeartRateRecord
import androidx.health.connect.client.records.Record
import androidx.health.connect.client.records.StepsRecord
import androidx.health.connect.client.records.TotalCaloriesBurnedRecord
import androidx.health.connect.client.records.WeightRecord
import androidx.health.connect.client.request.AggregateGroupByPeriodRequest
import androidx.health.connect.client.request.AggregateRequest
import androidx.health.connect.client.request.ReadRecordsRequest
import androidx.health.connect.client.time.TimeRangeFilter
import com.getcapacitor.JSArray
import com.getcapacitor.JSObject
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.Period
import java.time.ZoneId
import java.time.ZoneOffset
import kotlin.reflect.KClass

/**
 * Lit les pas, les exercices et les pesées dans Santé Connect.
 *
 * Rien n'est interprété ici : le serveur (pwa/core/sante.py) range les types
 * d'exercice, écarte la musculation et les doublons. Il se corrige sans
 * réinstaller l'application, ce fichier non.
 */
@RequiresApi(Build.VERSION_CODES.O)
class LecteurSante(context: Context) {

    private val client = HealthConnectClient.getOrCreate(context)

    /** Les noms courts des autorisations données : « pas », « exercices »… */
    suspend fun accordees(): List<String> {
        val donnees = client.permissionController.getGrantedPermissions()
        return PERMISSIONS.filterValues { it in donnees }.keys.toList()
    }

    suspend fun retirer() = client.permissionController.revokeAllPermissions()

    suspend fun lire(jours: Int, poids: Boolean): JSObject {
        val droits = accordees()
        val debut = LocalDate.now().minusDays(jours - 1L).atStartOfDay()
        return JSObject()
            .put("pas", if ("pas" in droits) lirePas(debut) else JSArray())
            .put("exercices", if ("exercices" in droits) lireExercices(debut, droits) else JSArray())
            .put("pesees", if (poids && "poids" in droits) lirePesees(debut) else JSArray())
    }

    /** Un total par jour, au fuseau du téléphone. Santé Connect y départage
     *  lui-même la montre et le téléphone, qui comptent les mêmes pas. */
    private suspend fun lirePas(debut: LocalDateTime): JSArray {
        val out = JSArray()
        client.aggregateGroupByPeriod(
            AggregateGroupByPeriodRequest(
                metrics = setOf(StepsRecord.COUNT_TOTAL),
                timeRangeFilter = TimeRangeFilter.between(debut, LocalDateTime.now()),
                timeRangeSlicer = Period.ofDays(1),
            )
        ).forEach { jour ->
            val pas = jour.result[StepsRecord.COUNT_TOTAL] ?: 0L
            if (pas > 0) {
                out.put(JSObject().put("date", jour.startTime.toLocalDate().toString()).put("pas", pas))
            }
        }
        return out
    }

    private suspend fun lireExercices(debut: LocalDateTime, droits: List<String>): JSArray {
        val out = JSArray()
        tout(ExerciseSessionRecord::class, debut).forEach { s ->
            out.put(
                JSObject()
                    .put("id", s.metadata.id)
                    .put("type", s.exerciseType)
                    .put("date", jourDe(s.startTime, s.startZoneOffset))
                    .put("debut", s.startTime.toString())
                    .put("fin", s.endTime.toString())
                    .put("distance_m", if ("distance" in droits) distance(s) else 0.0)
                    .put("calories", if ("calories" in droits) calories(s) else 0.0)
                    .put("fc_moy", if ("cardiaque" in droits) frequence(s) else 0L)
            )
        }
        return out
    }

    /** Mesurée par l'app qui a écrit l'exercice : le téléphone, dans la même
     *  poche, enregistre parfois sa propre distance. */
    private suspend fun distance(s: ExerciseSessionRecord): Double = client.aggregate(
        AggregateRequest(
            metrics = setOf(DistanceRecord.DISTANCE_TOTAL),
            timeRangeFilter = TimeRangeFilter.between(s.startTime, s.endTime),
            dataOriginFilter = setOf(s.metadata.dataOrigin),
        )
    )[DistanceRecord.DISTANCE_TOTAL]?.inMeters ?: 0.0

    private suspend fun frequence(s: ExerciseSessionRecord): Long = client.aggregate(
        AggregateRequest(
            metrics = setOf(HeartRateRecord.BPM_AVG),
            timeRangeFilter = TimeRangeFilter.between(s.startTime, s.endTime),
            dataOriginFilter = setOf(s.metadata.dataOrigin),
        )
    )[HeartRateRecord.BPM_AVG] ?: 0L

    /** La somme des dépenses écrites pour cet exercice, et non le total calculé
     *  par Santé Connect : lui comble les trous avec le métabolisme de repos.
     *  0 si rien n'est écrit : le serveur l'estime alors comme une saisie. */
    private suspend fun calories(s: ExerciseSessionRecord): Double = client.readRecords(
        ReadRecordsRequest(
            recordType = TotalCaloriesBurnedRecord::class,
            timeRangeFilter = TimeRangeFilter.between(s.startTime, s.endTime),
            dataOriginFilter = setOf(s.metadata.dataOrigin),
        )
    ).records
        .filter { it.startTime >= s.startTime && it.endTime <= s.endTime }
        .sumOf { it.energy.inKilocalories }

    private suspend fun lirePesees(debut: LocalDateTime): JSArray {
        val out = JSArray()
        tout(WeightRecord::class, debut).sortedBy { it.time }.forEach { p ->
            out.put(JSObject().put("date", jourDe(p.time, p.zoneOffset)).put("kg", p.weight.inKilograms))
        }
        return out
    }

    private suspend fun <T : Record> tout(type: KClass<T>, debut: LocalDateTime): List<T> {
        val out = mutableListOf<T>()
        var page: String? = null
        do {
            val rep = client.readRecords(
                ReadRecordsRequest(
                    recordType = type,
                    timeRangeFilter = TimeRangeFilter.between(
                        debut.atZone(ZoneId.systemDefault()).toInstant(), Instant.now()
                    ),
                    pageToken = page,
                )
            )
            out += rep.records
            page = rep.pageToken
        } while (!page.isNullOrEmpty() && out.size < MAXIMUM)
        return out
    }

    private fun jourDe(t: Instant, decalage: ZoneOffset?): String =
        t.atZone(decalage ?: ZoneId.systemDefault()).toLocalDate().toString()

    companion object {
        private const val MAXIMUM = 500

        private val PERMISSIONS = linkedMapOf(
            "pas" to HealthPermission.getReadPermission(StepsRecord::class),
            "exercices" to HealthPermission.getReadPermission(ExerciseSessionRecord::class),
            "distance" to HealthPermission.getReadPermission(DistanceRecord::class),
            "calories" to HealthPermission.getReadPermission(TotalCaloriesBurnedRecord::class),
            "cardiaque" to HealthPermission.getReadPermission(HeartRateRecord::class),
            "poids" to HealthPermission.getReadPermission(WeightRecord::class),
        )

        fun dispo(context: Context): String = when (HealthConnectClient.getSdkStatus(context)) {
            HealthConnectClient.SDK_AVAILABLE -> "ok"
            HealthConnectClient.SDK_UNAVAILABLE_PROVIDER_UPDATE_REQUIRED -> "installer"
            else -> "non"
        }

        /** La fenêtre d'autorisation d'Android. Le poids n'y figure que s'il
         *  a été coché sur la page. */
        fun demande(context: Context, poids: Boolean): Intent =
            PermissionController.createRequestPermissionResultContract().createIntent(
                context, PERMISSIONS.filterKeys { poids || it != "poids" }.values.toSet()
            )

        fun reglages(): Intent = Intent(HealthConnectClient.ACTION_HEALTH_CONNECT_SETTINGS)
    }
}
