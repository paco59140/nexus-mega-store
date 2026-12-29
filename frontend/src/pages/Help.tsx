import { useState } from "react";
import { Link } from "react-router-dom";
import { t } from "../prefs";
import { Card, Page } from "../ui";

const SECTIONS: Record<string, [string, string, string]> = {
  install: ["Installer une application", "Ouvrez une fiche, puis « Installer ». NEXUS choisit des ports libres, crée les mots de passe et montre tout ce qui sera fait avant d'agir. « Simuler » ne modifie rien.", "/store"],
  trust: ["Comprendre l'indice de confiance", "Il va de 0 à 100 : nombre de sources, maintenance, risques, qualité du modèle, licence, essais réels et traçabilité. Une donnée absente rapporte zéro et baisse la couverture. Il est plafonné pour une application bloquée, à risque critique ou abandonnée. Ce n'est pas un avis d'utilisateurs.", "/store?sort=trust"],
  backup: ["Sauvegarder et restaurer", "Définissez une phrase de récupération, planifiez une sauvegarde, puis ajoutez une destination sur un autre disque ou un autre serveur. Essayez une restauration « dans une copie » : l'application d'origine n'est pas touchée.", "/backups"],
  update: ["Mettre à jour sans risque", "NEXUS sauvegarde l'application, la met à jour, contrôle qu'elle répond, puis revient seul à l'ancienne version en cas d'échec.", "/updates"],
  https: ["Activer HTTPS", "La commande crée un certificat valable seulement pour l'adresse de ce serveur. Aucun port n'est ouvert sur votre box. Installez ensuite l'autorité locale sur vos appareils, depuis la page Sécurité.", "/security"],
  proxy: ["Utiliser votre propre mandataire", "Caddy, Nginx, Traefik ou Tailscale Serve peuvent servir NEXUS en HTTPS. Ajoutez le nom choisi à NEXUS_ALLOWED_HOSTS et faites suivre les en-têtes Host et X-Forwarded-Proto. La page Intégrations prépare les fichiers ; NEXUS ne modifie jamais votre mandataire.", "/integrations"],
  firewall: ["Les conteneurs ne communiquent pas", "Certains systèmes, dont UGOS, filtrent les échanges entre conteneurs. Le diagnostic explique la situation sans rien changer. Le gardien n'est utile que dans ce cas.", "/networks"],
  private: ["Vie privée et connexions sortantes", "NEXUS n'envoie aucune statistique. Il contacte seulement les catalogues activés, les registres d'images, les sites des logos et, si vous l'avez réglée, votre adresse Ollama. Désactivez une source pour ne plus la contacter.", "/sources"],
  lost: ["Mot de passe oublié", "Un autre administrateur peut créer un nouveau compte. Sans autre administrateur, restaurez une sauvegarde de NEXUS dont vous connaissez le mot de passe.", "/settings"],
  remove: ["Retirer NEXUS", "Vos applications continuent de tourner et aucune donnée n'est effacée.", ""],
};
const CMD: Record<string, string> = { https: "sudo sh scripts/https.sh --activer --noms=nas.local", firewall: "sudo python3 deployment/gardien/nexus_gardien.py --diagnostic", remove: "sh scripts/uninstall.sh" };

export function Help() {
  const [q, setQ] = useState(""), l = Object.entries(SECTIONS).filter(([, x]) => `${t(x[0])} ${t(x[1])}`.toLowerCase().includes(q.toLowerCase()));
  return <Page title={t("Aide")} intro={t("Les réponses aux questions courantes, sans quitter NEXUS.")}>
    <div className="filters"><input type="search" aria-label={t("Rechercher dans l'aide")} placeholder={t("HTTPS, sauvegarde, pare-feu…")} value={q} onChange={(e) => setQ(e.target.value)} /></div>
    {l.length ? <div className="grid two">{l.map(([k, [a, b, to]]) => <Card key={k} title={t(a)}><p>{t(b)}</p>{CMD[k] && <pre className="block" tabIndex={0}>{CMD[k]}</pre>}{to && <p><Link to={to}>{t("Ouvrir la page concernée")}</Link></p>}</Card>)}</div> : <p className="empty">{t("Aucune réponse trouvée.")} <Link to="/assistant" state={{ ask: q }}>{t("Demander à l'assistant")}</Link></p>}
    <Card title={t("Raccourcis du clavier")}><dl><dt><kbd>/</kbd></dt><dd>{t("Aller à la recherche")}</dd><dt><kbd>Ctrl K</kbd></dt><dd>{t("Aller à la recherche, même depuis un champ")}</dd><dt><kbd>↑</kbd> <kbd>↓</kbd></dt><dd>{t("Parcourir les résultats")}</dd><dt><kbd>Esc</kbd></dt><dd>{t("Fermer une fenêtre ou le menu")}</dd></dl></Card></Page>;
}
