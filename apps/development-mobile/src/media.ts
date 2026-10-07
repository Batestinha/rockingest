import * as Crypto from "expo-crypto";
import { Directory, File, Paths } from "expo-file-system";
import * as ImagePicker from "expo-image-picker";

export type CapturedPhoto = {
  uri: string;
  sha256: string;
};

function digestToHex(digest: ArrayBuffer): string {
  return Array.from(new Uint8Array(digest), (value) => value.toString(16).padStart(2, "0")).join("");
}

export async function capturePhoto(): Promise<CapturedPhoto | null> {
  const permission = await ImagePicker.requestCameraPermissionsAsync();
  if (!permission.granted) {
    throw new Error("Camera permission is required to capture field evidence.");
  }

  const result = await ImagePicker.launchCameraAsync({
    mediaTypes: ["images"],
    quality: 0.85,
    exif: false
  });
  if (result.canceled || !result.assets[0]) {
    return null;
  }

  const mediaDirectory = new Directory(Paths.document, "m0-media");
  if (!mediaDirectory.exists) {
    mediaDirectory.create({ idempotent: true, intermediates: true });
  }

  const source = new File(result.assets[0].uri);
  const extension = source.extension || ".jpg";
  const destination = new File(mediaDirectory, `${Crypto.randomUUID()}${extension}`);
  await source.copy(destination);
  const digest = await Crypto.digest(Crypto.CryptoDigestAlgorithm.SHA256, await destination.arrayBuffer());

  return {
    uri: destination.uri,
    sha256: digestToHex(digest)
  };
}
