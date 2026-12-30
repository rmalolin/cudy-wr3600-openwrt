#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Reuse the pre-existing Broadcom netdevs; netifd owns hostapd lifecycle.
. /lib/netifd/netifd-wireless.sh
. /lib/netifd/hostapd.sh
init_wireless_driver "$@"

drv_mac80211_init_device_config() {
	hostapd_common_add_device_config
	config_add_string path phy 'macaddr:macaddr'
	config_add_int beacon_int txpower
}

drv_mac80211_init_iface_config() {
	hostapd_common_add_bss_config
	config_add_string 'macaddr:macaddr' ifname
	config_add_int dtim_period max_listen_int
}

drv_mac80211_init_vlan_config() { :; }
drv_mac80211_init_station_config() { :; }

wl66_log() { logger -t wl66 "$*"; }

wl66_phy_ifname() {
	local d
	for d in /sys/class/net/*/phy80211; do
		[ -e "$d" ] || continue
		[ "$(basename "$(readlink -f "$d")")" = "$1" ] || continue
		basename "$(dirname "$d")"
		return 0
	done
	return 1
}

wl66_validate_ap() {
	[ "${#1}" -ge 1 ] && [ "${#1}" -le 32 ] || return 1
	case "$2" in psk2|psk2+ccmp) ;; *) return 1;; esac
	[ "${#3}" -ge 8 ] && [ "${#3}" -le 64 ] || return 1
	if [ "${#3}" -eq 64 ]; then
		case "$3" in *[!0-9a-fA-F]*) return 1;; esac
	fi
}

wl66_setup_ap() {
	local name="$1" ifname ssid encryption key hostapd_cfg
	[ -z "$ap_ifname" ] || { ap_error=1; return 1; }
	json_select config
	json_get_vars ifname ssid encryption key
	if ! wl66_validate_ap "$ssid" "$encryption" "$key"; then
		json_select ..
		ap_error=1
		return 1
	fi
	if [ -n "$ifname" ] && [ "$ifname" != "$radio_ifname" ]; then
		json_select ..
		ap_error=1
		return 1
	fi
	[ "$network_bridge" = br-lan ] || {
		json_select ..
		ap_error=1
		return 1
	}
	ifname="$radio_ifname"
	append hostapd_cfg "interface=$radio_ifname" "$N"
	hostapd_set_bss_options hostapd_cfg "$phy" "$name" || {
		json_select ..
		ap_error=1
		return 1
	}
	json_select ..
	printf '%s\n' "$hostapd_cfg" >> "$hostapd_conf_file"
	sed -i '/^qos_map_set=/d' "$hostapd_conf_file"
	ap_ifname="$radio_ifname"
	wireless_add_vif "$name" "$ap_ifname"
}

wl66_stop_ap() {
	local phy="$1" pid pidfile attempt=0
	case "$phy" in phy0|phy1) ;; *) return 1;; esac
	pidfile="/var/run/wifi-$phy.pid"
	[ -s "$pidfile" ] || return 0
	pid=$(cat "$pidfile")
	case "$pid" in ''|*[!0-9]*) return 1;; esac
	[ "$pid" -gt 1 ] || return 1
	if kill -0 "$pid" 2>/dev/null; then
		[ "$(readlink -f "/proc/$pid/exe")" = "$(readlink -f /usr/sbin/hostapd)" ] || return 1
		tr '\0' '\n' < "/proc/$pid/cmdline" | grep -Fxq "/var/run/hostapd-$phy.conf" || return 1
		kill -TERM "$pid" || return 1
		while kill -0 "$pid" 2>/dev/null && [ "$attempt" -lt 5 ]; do
			sleep 1
			attempt=$((attempt + 1))
		done
		! kill -0 "$pid" 2>/dev/null || return 1
	fi
	rm -f "$pidfile"
}

drv_mac80211_setup() {
	local phy country htmode txpower radio_ifname
	local ap_ifname ap_error=0 hostapd_conf_file pidfile pid attempt=0
	json_select config
	json_get_vars phy country htmode txpower
	json_select ..
	[ "$country" = RU ] && [ "$auto_channel" = 0 ] || {
		wireless_setup_failed QUALIFIED_COUNTRY_AND_FIXED_CHANNEL_REQUIRED
		return 1
	}
	radio_ifname="$(wl66_phy_ifname "$phy")" || {
		wireless_setup_failed NO_IFNAME
		return 1
	}
	# netifd can call setup again on an active AP when its LAN bridge changes.
	wl66_stop_ap "$phy" || {
		wireless_setup_failed HOSTAPD_STOP_FAILED
		return 1
	}
	umask 077
	hostapd_conf_file="/var/run/hostapd-$phy.conf"
	pidfile="/var/run/wifi-$phy.pid"
	json_select config
	hostapd_prepare_device_config "$hostapd_conf_file" nl80211
	json_select ..
	printf '%s\n' "channel=$channel" ieee80211n=1 wmm_enabled=1 >> "$hostapd_conf_file"
	ap_ifname=
	for_each_interface ap wl66_setup_ap
	[ "$ap_error" = 0 ] && [ -n "$ap_ifname" ] || {
		wireless_setup_failed ONE_LAN_AP_WITH_SSID_AND_WPA2_KEY_REQUIRED
		return 1
	}
	/usr/sbin/wl66-chan "$ap_ifname" "$band" "$channel" "$htmode" pre "${txpower:-10}" || {
		wireless_setup_failed RADIO_PREPARE_FAILED
		return 1
	}
	/usr/sbin/hostapd -s -P "$pidfile" -B "$hostapd_conf_file" || {
		wireless_setup_failed HOSTAPD_START_FAILED
		return 1
	}
	while [ ! -s "$pidfile" ] && [ "$attempt" -lt 5 ]; do
		sleep 1
		attempt=$((attempt + 1))
	done
	pid=$(cat "$pidfile" 2>/dev/null)
	[ -n "$pid" ] && [ "$pid" -gt 1 ] && kill -0 "$pid" 2>/dev/null || {
		wireless_setup_failed HOSTAPD_PID_FAILED
		return 1
	}
	wireless_add_process "$pid" /usr/sbin/hostapd 1
	/usr/sbin/wl66-chan "$ap_ifname" "$band" "$channel" "$htmode" post "${txpower:-10}" || {
		wl66_stop_ap "$phy"
		wireless_setup_failed RADIO_POWER_FAILED
		return 1
	}
	wireless_set_data phy="$phy"
	wireless_set_up
}

drv_mac80211_teardown() {
	local phy
	json_select data
	json_get_vars phy
	json_select ..
	# Current netifd ucode has no PROCESS_KILL_ALL notification handler.
	wl66_stop_ap "$phy"
}

drv_mac80211_cleanup() { :; }
add_driver mac80211
