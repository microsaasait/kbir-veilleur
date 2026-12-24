// Ligne de secours de K-BOT : un second appareil lié au numéro K-BOT, dont les clés vivent sur le
// disque de la VM. N'utilise NI Supabase NI le worker K-Chat : c'est ce qui lui permet de prévenir
// quand ils sont en panne. Se connecte, envoie, repart (aucune mémoire occupée le reste du temps).
//
//   jumeler   affiche un code à saisir sur le téléphone de K-BOT (Appareils connectés → Associer
//             avec un numéro de téléphone)
//   envoyer   envoie le texte lu sur l'entrée standard à SECOURS_DEST
//   verifier  se connecte sans rien envoyer (WhatsApp oublie un appareil muet 14 jours)
import { makeWASocket, useMultiFileAuthState, fetchLatestWaWebVersion, DisconnectReason } from '@whiskeysockets/baileys';
import pino from 'pino';
import { readdir, rm } from 'node:fs/promises';

// libsignal imprime des clés privées sur la console : on la coupe, seules nos lignes sortent.
const dire = (t) => process.stdout.write(`${t}\n`);
for (const m of ['log', 'info', 'warn', 'error', 'debug']) console[m] = () => {};

const mode = process.argv[2];
const chiffres = (s) => (s ?? '').replace(/\D/g, '');
const numero = chiffres(process.env.SECOURS_NUMERO);
const dest = chiffres(process.env.SECOURS_DEST);
const fin = (code, texte) => { dire(texte); setTimeout(() => process.exit(code), 300); };
setTimeout(() => fin(1, 'secours : délai dépassé'), mode === 'jumeler' ? 180_000 : 45_000);

let texte = '';
if (mode === 'envoyer') { for await (const c of process.stdin) texte += c; texte = texte.trim().slice(0, 2000); }
if (!['jumeler', 'envoyer', 'verifier'].includes(mode) || !numero || (mode === 'envoyer' && (!dest || !texte))) {
  dire('secours : usage ou configuration incorrecte'); process.exit(2);
}

// `account` n'existe qu'une fois le jumelage accepté par le téléphone (`me` est posé dès la demande de code).
let { state, saveCreds } = await useMultiFileAuthState('/auth');
if (mode !== 'jumeler' && !state.creds.account) { dire('secours : pas encore jumelé'); process.exit(3); }
if (mode === 'jumeler' && state.creds.account) { dire('secours : déjà jumelé'); process.exit(0); }
if (mode === 'jumeler') {
  // Restes d'une tentative abandonnée : avec eux, WhatsApp refuserait la connexion.
  for (const f of await readdir('/auth')) await rm(`/auth/${f}`, { force: true });
  ({ state, saveCreds } = await useMultiFileAuthState('/auth'));
}
const { version, isLatest } = await fetchLatestWaWebVersion({});

let demande = false;
let essais = 0;
function connecter() {
  const sock = makeWASocket({
    auth: state, logger: pino({ level: 'silent' }), ...(isLatest ? { version } : {}),
    markOnlineOnConnect: false, syncFullHistory: false, shouldSyncHistoryMessage: () => false, generateHighQualityLinkPreview: false,
  });
  sock.ev.on('creds.update', saveCreds);
  sock.ev.on('connection.update', async ({ connection, lastDisconnect, qr }) => {
    try {
      if (qr && mode === 'jumeler' && !demande) {
        demande = true;
        const code = await sock.requestPairingCode(numero);
        dire(`CODE ${code.slice(0, 4)}-${code.slice(4)}`);
      }
      if (connection === 'open') {
        if (mode === 'envoyer') {
          const envoye = new Promise((ok) => sock.ev.on('messages.update', (l) => { if (l.some((u) => (u.update.status ?? 0) >= 2)) ok(true); }));
          await sock.sendMessage(`${dest}@s.whatsapp.net`, { text: texte });
          await Promise.race([envoye, new Promise((ok) => setTimeout(ok, 6_000))]);
        } else await new Promise((ok) => setTimeout(ok, mode === 'jumeler' ? 15_000 : 5_000));
        await saveCreds();
        fin(0, `secours : ${mode} ok`);
      }
      if (connection === 'close') {
        const code = lastDisconnect?.error?.output?.statusCode;
        if (code === DisconnectReason.loggedOut) return fin(4, 'secours : appareil retiré par WhatsApp, à jumeler de nouveau');
        // 515 : redémarrage normal juste après le jumelage.
        if (++essais <= 5) setTimeout(connecter, code === 515 ? 500 : 2_000); else fin(1, `secours : connexion refusée (${code})`);
      }
    } catch (e) { fin(1, `secours : ${String(e?.message ?? e).slice(0, 160)}`); }
  });
}
connecter();
