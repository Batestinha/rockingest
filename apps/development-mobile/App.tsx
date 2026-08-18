import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  Image,
  Pressable,
  SafeAreaView,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View
} from "react-native";
import { StatusBar } from "expo-status-bar";
import * as Location from "expo-location";
import * as Network from "expo-network";
import { Camera, GeoJSONSource, Layer, Map, UserLocation } from "@maplibre/maplibre-react-native";
import { getDatabase, listObservations, pendingMutationCount, saveObservation, type Observation } from "./src/database";
import { capturePhoto, type CapturedPhoto } from "./src/media";
import { downloadPilotMapPack, pilotMapPackState, type MapPackState } from "./src/offlineMap";
import { DEMO_MAP_STYLE, PILOT_SITE } from "./src/site";

type Coordinates = {
  latitude: number;
  longitude: number;
};

const initialMapState: MapPackState = { id: null, state: "missing", percentage: 0 };

function ActionButton(props: { label: string; onPress: () => void; disabled?: boolean; secondary?: boolean }) {
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={props.label}
      disabled={props.disabled}
      onPress={props.onPress}
      style={({ pressed }) => [
        styles.button,
        props.secondary && styles.buttonSecondary,
        props.disabled && styles.buttonDisabled,
        pressed && !props.disabled && styles.buttonPressed
      ]}
    >
      <Text style={[styles.buttonText, props.secondary && styles.buttonSecondaryText]}>{props.label}</Text>
    </Pressable>
  );
}

function observationFeatures(observations: Observation[]): GeoJSON.FeatureCollection<GeoJSON.Point> {
  return {
    type: "FeatureCollection",
    features: observations
      .filter((item) => item.latitude !== null && item.longitude !== null)
      .map((item) => ({
        type: "Feature",
        id: item.id,
        properties: { note: item.note },
        geometry: {
          type: "Point",
          coordinates: [item.longitude as number, item.latitude as number]
        }
      }))
  };
}

export default function App() {
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [coordinates, setCoordinates] = useState<Coordinates | null>(null);
  const [photo, setPhoto] = useState<CapturedPhoto | null>(null);
  const [observations, setObservations] = useState<Observation[]>([]);
  const [pendingCount, setPendingCount] = useState(0);
  const [cipherVersion, setCipherVersion] = useState("checking");
  const [mapPack, setMapPack] = useState<MapPackState>(initialMapState);
  const networkState = Network.useNetworkState();

  const refreshRecords = useCallback(async () => {
    const [records, queued] = await Promise.all([listObservations(), pendingMutationCount()]);
    setObservations(records);
    setPendingCount(queued);
  }, []);

  useEffect(() => {
    let active = true;
    void (async () => {
      try {
        const [database, packState] = await Promise.all([getDatabase(), pilotMapPackState()]);
        if (!active) return;
        setCipherVersion(database.cipherVersion);
        setMapPack(packState);
        await refreshRecords();
      } catch (error) {
        Alert.alert("Startup failed", error instanceof Error ? error.message : String(error));
      } finally {
        if (active) setReady(true);
      }
    })();
    return () => {
      active = false;
    };
  }, [refreshRecords]);

  const features = useMemo(() => observationFeatures(observations), [observations]);
  const online = networkState.isConnected === true && networkState.isInternetReachable !== false;

  const locate = useCallback(async () => {
    setBusy(true);
    try {
      const permission = await Location.requestForegroundPermissionsAsync();
      if (!permission.granted) {
        throw new Error("Location permission is required for field coordinates.");
      }
      const position = await Location.getCurrentPositionAsync({ accuracy: Location.Accuracy.High });
      setCoordinates({ latitude: position.coords.latitude, longitude: position.coords.longitude });
    } catch (error) {
      Alert.alert("Location unavailable", error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }, []);

  const takePhoto = useCallback(async () => {
    setBusy(true);
    try {
      const captured = await capturePhoto();
      if (captured) setPhoto(captured);
    } catch (error) {
      Alert.alert("Photo unavailable", error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }, []);

  const save = useCallback(async () => {
    if (!note.trim()) {
      Alert.alert("Add a note", "A short field note is required for this proof.");
      return;
    }
    setBusy(true);
    try {
      await saveObservation({
        note,
        latitude: coordinates?.latitude ?? null,
        longitude: coordinates?.longitude ?? null,
        photoUri: photo?.uri ?? null,
        photoSha256: photo?.sha256 ?? null
      });
      setNote("");
      setCoordinates(null);
      setPhoto(null);
      await refreshRecords();
    } catch (error) {
      Alert.alert("Could not save", error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }, [coordinates, note, photo, refreshRecords]);

  const downloadMap = useCallback(async () => {
    setBusy(true);
    try {
      await downloadPilotMapPack(setMapPack);
    } catch (error) {
      setMapPack({ id: null, state: "error", percentage: 0, message: error instanceof Error ? error.message : String(error) });
    } finally {
      setBusy(false);
    }
  }, []);

  if (!ready) {
    return (
      <SafeAreaView style={styles.loading}>
        <ActivityIndicator size="large" />
        <Text style={styles.muted}>Opening encrypted field storage…</Text>
      </SafeAreaView>
    );
  }

  return (
    <SafeAreaView style={styles.safeArea}>
      <StatusBar style="dark" />
      <ScrollView contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled">
        <View style={styles.header}>
          <View>
            <Text style={styles.eyebrow}>TOPO MARÉ · M0</Text>
            <Text style={styles.title}>Offline field proof</Text>
          </View>
          <View style={[styles.statusPill, online ? styles.online : styles.offline]}>
            <Text style={styles.statusText}>{online ? "Online" : "Offline"}</Text>
          </View>
        </View>

        <View style={styles.card}>
          <Text style={styles.cardLabel}>Pilot site</Text>
          <Text style={styles.siteName}>{PILOT_SITE.name}</Text>
          <Text style={styles.muted}>{PILOT_SITE.locality}</Text>
          <View style={styles.factRow}>
            <Text style={styles.fact}>SQLCipher: {cipherVersion}</Text>
            <Text style={styles.fact}>Queued: {pendingCount}</Text>
          </View>
        </View>

        <View style={styles.mapCard}>
          <Map mapStyle={DEMO_MAP_STYLE} style={styles.map} attribution>
            <Camera initialViewState={{ center: [PILOT_SITE.longitude, PILOT_SITE.latitude], zoom: 14 }} />
            <UserLocation accuracy />
            <GeoJSONSource
              id="pilot-site"
              data={{
                type: "Feature",
                properties: { name: PILOT_SITE.name },
                geometry: { type: "Point", coordinates: [PILOT_SITE.longitude, PILOT_SITE.latitude] }
              }}
            >
              <Layer id="pilot-site-marker" type="circle" paint={{ "circle-radius": 9, "circle-color": "#e05b36", "circle-stroke-width": 3, "circle-stroke-color": "#ffffff" }} />
            </GeoJSONSource>
            <GeoJSONSource id="observations" data={features}>
              <Layer id="observation-markers" type="circle" paint={{ "circle-radius": 6, "circle-color": "#18736a", "circle-stroke-width": 2, "circle-stroke-color": "#ffffff" }} />
            </GeoJSONSource>
          </Map>
          <View style={styles.mapFooter}>
            <Text style={styles.mapStatus}>Offline map: {mapPack.state}{mapPack.state === "active" ? ` ${mapPack.percentage}%` : ""}</Text>
            <ActionButton label={mapPack.state === "complete" ? "Map downloaded" : "Download map"} onPress={downloadMap} disabled={busy || mapPack.state === "complete"} secondary />
          </View>
          {mapPack.message ? <Text style={styles.error}>{mapPack.message}</Text> : null}
        </View>

        <View style={styles.card}>
          <Text style={styles.cardLabel}>New field observation</Text>
          <TextInput
            accessibilityLabel="Field observation"
            multiline
            onChangeText={setNote}
            placeholder="Rock, landing, access, hazard, or line notes…"
            style={styles.input}
            value={note}
          />
          <View style={styles.actionRow}>
            <ActionButton label={coordinates ? "GPS captured" : "Capture GPS"} onPress={locate} disabled={busy} secondary />
            <ActionButton label={photo ? "Photo captured" : "Take photo"} onPress={takePhoto} disabled={busy} secondary />
          </View>
          {coordinates ? <Text style={styles.muted}>GPS {coordinates.latitude.toFixed(5)}, {coordinates.longitude.toFixed(5)}</Text> : null}
          {photo ? <Image accessibilityLabel="Captured field evidence" source={{ uri: photo.uri }} style={styles.photoPreview} /> : null}
          <ActionButton label="Save offline" onPress={save} disabled={busy} />
        </View>

        <View style={styles.sectionHeader}>
          <Text style={styles.sectionTitle}>Saved on this device</Text>
          <Text style={styles.muted}>{observations.length} observation{observations.length === 1 ? "" : "s"}</Text>
        </View>
        {observations.length === 0 ? (
          <View style={styles.empty}><Text style={styles.muted}>No field observations yet.</Text></View>
        ) : observations.map((item) => (
          <View key={item.id} style={styles.observationCard}>
            <Text style={styles.observationNote}>{item.note}</Text>
            <Text style={styles.muted}>{new Date(item.createdAt).toLocaleString()} · {item.syncState}</Text>
            {item.latitude !== null && item.longitude !== null ? <Text style={styles.muted}>GPS {item.latitude.toFixed(5)}, {item.longitude.toFixed(5)}</Text> : null}
            {item.photoUri ? <Image accessibilityLabel="Saved field evidence" source={{ uri: item.photoUri }} style={styles.savedPhoto} /> : null}
          </View>
        ))}
      </ScrollView>
    </SafeAreaView>
  );
}

const colors = {
  background: "#f2f1eb",
  card: "#ffffff",
  ink: "#17211f",
  muted: "#68726f",
  green: "#18736a",
  paleGreen: "#dcece8",
  orange: "#e05b36",
  border: "#d9dedb"
};

const styles = StyleSheet.create({
  safeArea: { flex: 1, backgroundColor: colors.background },
  loading: { flex: 1, alignItems: "center", justifyContent: "center", gap: 12, backgroundColor: colors.background },
  content: { padding: 18, paddingBottom: 48, gap: 16 },
  header: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", marginTop: 8 },
  eyebrow: { color: colors.green, fontSize: 12, fontWeight: "800", letterSpacing: 1.3 },
  title: { color: colors.ink, fontSize: 29, lineHeight: 34, fontWeight: "800" },
  statusPill: { borderRadius: 999, paddingHorizontal: 12, paddingVertical: 7 },
  online: { backgroundColor: colors.paleGreen },
  offline: { backgroundColor: "#f5d8ce" },
  statusText: { color: colors.ink, fontWeight: "700" },
  card: { backgroundColor: colors.card, borderRadius: 18, borderWidth: 1, borderColor: colors.border, padding: 16, gap: 10 },
  mapCard: { overflow: "hidden", backgroundColor: colors.card, borderRadius: 18, borderWidth: 1, borderColor: colors.border },
  cardLabel: { color: colors.green, textTransform: "uppercase", fontSize: 12, fontWeight: "800", letterSpacing: 0.8 },
  siteName: { color: colors.ink, fontSize: 22, fontWeight: "800" },
  muted: { color: colors.muted, fontSize: 13, lineHeight: 18 },
  factRow: { flexDirection: "row", flexWrap: "wrap", gap: 8, marginTop: 2 },
  fact: { color: colors.ink, backgroundColor: colors.background, borderRadius: 8, paddingHorizontal: 9, paddingVertical: 6, fontSize: 12, fontWeight: "600" },
  map: { height: 310 },
  mapFooter: { padding: 12, gap: 8 },
  mapStatus: { color: colors.ink, fontWeight: "700" },
  error: { color: "#a33827", paddingHorizontal: 12, paddingBottom: 12 },
  input: { minHeight: 112, borderWidth: 1, borderColor: colors.border, borderRadius: 12, padding: 12, color: colors.ink, textAlignVertical: "top", backgroundColor: "#fbfbf8" },
  actionRow: { flexDirection: "row", gap: 8 },
  button: { minHeight: 44, flexGrow: 1, alignItems: "center", justifyContent: "center", borderRadius: 12, paddingHorizontal: 14, paddingVertical: 10, backgroundColor: colors.green },
  buttonSecondary: { backgroundColor: colors.paleGreen },
  buttonDisabled: { opacity: 0.52 },
  buttonPressed: { opacity: 0.8 },
  buttonText: { color: "#ffffff", fontWeight: "800" },
  buttonSecondaryText: { color: colors.green },
  photoPreview: { height: 180, width: "100%", borderRadius: 12, backgroundColor: colors.background },
  sectionHeader: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", marginTop: 4 },
  sectionTitle: { color: colors.ink, fontSize: 19, fontWeight: "800" },
  empty: { borderWidth: 1, borderStyle: "dashed", borderColor: colors.border, borderRadius: 16, padding: 22, alignItems: "center" },
  observationCard: { backgroundColor: colors.card, borderRadius: 15, borderWidth: 1, borderColor: colors.border, padding: 14, gap: 6 },
  observationNote: { color: colors.ink, fontSize: 16, lineHeight: 22, fontWeight: "600" },
  savedPhoto: { height: 130, width: "100%", borderRadius: 10, marginTop: 4, backgroundColor: colors.background }
});
