#!/usr/bin/python
import sys
import yaml
import logging
import os
import tempfile
import argparse
import time
import broadlink_ac_mqtt.AcToMqtt as AcToMqtt
##Imported by name: the module above is aliased to the same name as the class it
##contains, so AcToMqtt.parse_device reads like a method call and is not one.
from broadlink_ac_mqtt.AcToMqtt import parse_device
import broadlink_ac_mqtt.classes.broadlink.ac_db as ac_db_version

import signal
import traceback

logger = logging.getLogger(__name__)
AC = None
softwareversion = "1.2.1"


pid = str(os.getpid())
pidfile = "ac_to_mqtt.pid"
pid_stale_time = 5
pid_last_update = 0


do_loop = False
running = False
 


#*****************************************  Get going methods ************************************************

def discover_and_dump_for_config(config):
	AC = AcToMqtt.AcToMqtt(config)
	devices = AC.discover()
	yaml_devices = []
	if devices == {}:
		print ("No devices found, make sure you are on same network broadcast segment as device/s")
		sys.exit()
	
	print ("*********** start copy below ************")
	for device in devices.values():
		yaml_devices.append(
			##decode back to str so PyYAML emits a plain string, not a !!binary blob
			{'name':device.name.encode('ascii','ignore').decode('ascii'),
			'ip':device.host[0]
			,'port':device.host[1]
			,'mac':device.status['macaddress']}
			)
		
	print (yaml.dump({'devices':yaml_devices}))
	print ("*********** stop copy above ************")
		
	sys.exit()



	
def read_config(config_file_path):
	
	config = {} 
	##Load config
	
	with open(config_file_path, "r") as ymlfile:
		config_file = yaml.load(ymlfile,Loader=yaml.SafeLoader)
	 
	##Service settings
	config["daemon_mode"] = config_file["service"]["daemon_mode"]
	config["update_interval"] = config_file["service"]["update_interval"]	
	config["self_discovery"] = config_file["service"]["self_discovery"]	
	##What ip to bind to
	config['bind_to_ip'] = config_file["service"].get("bind_to_ip") or None

	 
	
	##Mqtt settings
	config["mqtt_host"] = config_file["mqtt"].get("host")
	config["mqtt_port"] = config_file["mqtt"].get("port")
	config["mqtt_user"]= config_file["mqtt"].get("user")
	config["mqtt_password"] = config_file["mqtt"].get("passwd")
	##set client id if set, otherwise just add timestamp to generic to prevent conflicts
	##.get(): an omitted client_id used to raise KeyError, not fall through. (@huncrys)
	config["mqtt_client_id"] = config_file["mqtt"].get("client_id") or 'broadlink_to_mqtt-'+str(time.time())
	config["mqtt_topic_prefix"] = config_file["mqtt"]["topic_prefix"]
	config["mqtt_auto_discovery_topic"] = config_file["mqtt"]["auto_discovery_topic"] if "auto_discovery_topic" in config_file["mqtt"] else False
	config["mqtt_auto_discovery_topic_retain"] = config_file["mqtt"]["auto_discovery_topic_retain"] if "auto_discovery_topic_retain" in config_file["mqtt"] else False
	
	

	if config["mqtt_topic_prefix"] and config["mqtt_topic_prefix"].endswith("/") == False:
		config["mqtt_topic_prefix"] = config["mqtt_topic_prefix"] + "/"
		
	
	##Devices	 
	if config_file['devices'] != None:
		config["devices"] = config_file['devices']
	else:
		config["devices"] = None	
	
	return config
				

def stop_if_already_running():
	if(check_if_running()):
		sys.exit()

def recover_missing_devices(AC, config, devices):
	"""Rebuild the configured devices absent from the map, in place.

	Units that were unreachable when the map was built would otherwise stay
	missing until someone restarts the daemon after an AC or router reboot.
	Only the absent ones are rebuilt, so units already up keep their
	authenticated session. Returns True when the map grew.
	"""
	missing = []
	for entry in config['devices']:
		try:
			##The very check make_device_objects applies, so an entry it will
			##always reject is never handed back to it.
			key = parse_device(entry)[0]
		except (KeyError, TypeError, ValueError, OverflowError):
			##Malformed entries are permanent and were already reported once at
			##startup; retrying them would just repeat that forever.
			continue
		if key not in devices:
			missing.append(entry)

	if not missing:
		return False

	##One attempt per pass: we are back in update_interval, and five blocking
	##connects per dead unit would stall polling of the healthy ones.
	recovered = AC.make_device_objects(missing, attempts = 1)
	if not recovered:
		return False

	devices.update(recovered)
	return True

def parse_log_level(value, default=logging.INFO):
	"""Accept names (DEBUG/INFO/...) or numeric levels; fall back to default."""
	if value is None or value == "":
		return default
	if isinstance(value, int):
		return value
	text = str(value).strip()
	if text.isdigit():
		return int(text)
	level = logging.getLevelName(text.upper())
	if isinstance(level, int):
		return level
	return default

def init_logging(level,log_file_path,console_level=None):

		if console_level is None:
			##Console never goes below INFO, so --debug can fill the log file
			##without flooding the add-on console; a quieter file level is still
			##respected. (The conditional this replaces computed the same thing.)
			console_level = max(level, logging.INFO)

		# Init logging
		logging.basicConfig(
			filename=log_file_path,
			##Root sits at the more verbose of the two -- numerically lower. Left
			##at the file level, LOG_LEVEL=WARNING with LOG_LEVEL_CONSOLE=DEBUG
			##would drop every DEBUG record here, before any handler saw it, and
			##the console setting would silently do nothing.
			level=min(level, console_level),
			format="%(asctime)s,%(msecs)d %(levelname)-8s [%(filename)s:%(lineno)d] %(message)s",

		)

		root = logging.getLogger('')
		##basicConfig is a no-op when the root already has handlers -- a second
		##call, or an embedding harness -- so set the threshold ourselves rather
		##than trusting it to have been applied.
		root.setLevel(min(level, console_level))
		##Put the file's own level back on the handler basicConfig just made. Only
		##file handlers: anything else on the root belongs to someone else.
		for handler in root.handlers:
			if isinstance(handler, logging.FileHandler):
				handler.setLevel(level)

		console = logging.StreamHandler()
		console.setLevel(console_level)
		# set a format which is simpler for console use
		formatter = logging.Formatter('%(message)s')

		# tell the handler to use this format
		console.setFormatter(formatter)
		logging.getLogger('').addHandler(console)

def touch_pid_file():
		global pid_last_update
		
		##No need to update very often
		if(pid_last_update + pid_stale_time -2 > time.time()):	
			return
		
		pid_last_update = time.time() 
		with open(pidfile, 'w') as f:
			f.write("%s,%s" % (os. getpid() ,pid_last_update))	

def check_if_running():
	
	##Check if there is pid, if there is, then check if valid or stale .. probably should add process id for race conditions but damn, this is a simple scripte.....
	logger.debug("Checking if already running")
	
	if os.path.isfile(pidfile):	
		
		logger.debug("%s already exists, checking if stale" % pidfile)
		
		##Check if stale
		f = open(pidfile, 'r') 
		if f.mode =="r":
			contents =f.read()
			contents = contents.split(',')
			
			##Stale, so go ahead
			if (1 in contents and (float(contents[1])+ pid_stale_time) < time.time()):
				logger.info("Pid is stale, so we'll just overwrite it go on")								
					
			else:				
				logger.info("Pid is still valid, so exit")																
				sys.exit()
			
	##Write current time
	touch_pid_file()
				

################ Signal handlers
def receiveSignal(signalNumber, frame):
	#print('Received:', signalNumber)
	stop(signalNumber, frame)
	return

def stop(signalNumber = 0, frame = 0):
	logger.info("Stopping")
	do_loop = False
	while running:
		logger.info("Waiting to stop")
		time.sleep(1)


	if AC is not None:
		AC.stop()
	##clean pid file
	if os.path.isfile(pidfile):
		os.unlink(pidfile)
	sys.exit()
	

def restart(signalNumber = 0, frame = 0):
	""

def init_signal():
#	signal.signal(signal.SIGUSR2, receiveSignal)
	#signal.signal(signal.SIGPIPE, receiveSignal)
	#signal.signal(signal.SIGALRM, receiveSignal)
	signal.signal(signal.SIGTERM, stop)


#################  Main startup ####################
				
def start():
	
	##Handle signal
	init_signal()
	
	##Just some defaults
	##Defaults		
	global AC	
	devices = {}			 
	
	
	# Argument parsing
	parser = argparse.ArgumentParser(		
		description='Aircon To MQTT v%s : Mqtt publisher of Duhnham Bush on the Pi.' % softwareversion			
	)
	
	##HomeAssistant stuff
	parser.add_argument("-Hd", "--dumphaconfig",help="Dump the devices as a HA manual config entry",action="store_true",default=False)
	parser.add_argument("-Hat", "--mqtt_auto_discovery_topic", help="If specified, will Send the MQTT autodiscovery config for all devices to topic")
	parser.add_argument("-b", "--background", help="Run in background",action="store_true",default=False)
	##Config helpers
	parser.add_argument("-S", "--discoverdump", help="Discover devices and dump config",action="store_true",default=False)
	
	#parser.add_argument("-dh", "--devicehost", help='Aircon Host IP, Default: %s ' % ac_host)
	#parser.add_argument("-dm", "--devicemac", help="Ac Mac Address, Default:  %s" % ac_mac)
	##MQTT stuff
	parser.add_argument("-ms", "--mqttserver", help='Mqtt Server, Default:')
	parser.add_argument("-mp", "--mqttport", help="Mqtt Port", type=int )
	parser.add_argument("-mU", "--mqttuser", help="Mqtt User" )
	parser.add_argument("-mP", "--mqttpassword", help="Mqtt Password" )
	
	##Generic
	parser.add_argument("-s", "--discover", help="Discover devices",action="store_true",default=False)
	parser.add_argument("-d", "--debug", help="set logging level to debug",action="store_true",default=False)
	parser.add_argument("-v", "--version", help="Print Verions",action="store_true")
	parser.add_argument("-dir", "--data_dir", help="Data Folder -- Default to folder script is located", default=False)
	parser.add_argument("-c", "--config", help="Config file path -- Default to folder script is located + 'config.yml'", default=False)
	parser.add_argument("-l", "--logfile", help="Logfile path -- Default to logs folder script is located", default=False)
	parser.add_argument("-T", "--test",help="send test set temperature packet, for testing only",action="store_true",default=False)
			
	##Parse args
	args = parser.parse_args()
	
	##Set the base path, if set use it, otherwise default to running folder
	if args.data_dir:
		if os.path.exists(args.data_dir):
			data_dir = args.data_dir
		else:
			print ("Path Not found for Datadir: %s" % (args.data_dir))
			sys.exit()
	else:
		data_dir = os.path.dirname(os.path.realpath(__file__))
		
	##Config File
	if args.config:
		if os.path.exists(args.config):
			config_file_path = args.config
		else:
			print ("Config file not found: %s" % (args.config))
			sys.exit()
			
	else:
		if os.path.exists(data_dir+'/settings/config.yml'):
			config_file_path = data_dir+'/settings/config.yml'
		else:
			config_file_path = data_dir+'/config.yml'
		
	
	##LogFile -- CLI > env LOG_FILE > default
	if args.logfile:
		log_file_path = args.logfile
	elif os.environ.get("LOG_FILE"):
		log_file_path = os.environ["LOG_FILE"]
	else:
		log_file_path = os.path.dirname(os.path.realpath(__file__))+'/log/out.log'

	##Log level -- --debug wins, then LOG_LEVEL env, then INFO default
	if args.debug:
		log_level = logging.DEBUG
	else:
		log_level = parse_log_level(os.environ.get("LOG_LEVEL"), logging.INFO)

	console_level = parse_log_level(os.environ.get("LOG_LEVEL_CONSOLE"), None)
	init_logging(log_level,log_file_path,console_level)
	
	logger.debug("%s v%s is starting up" % (__file__, softwareversion))
	##getLevelName rather than a hand-written map: that map stopped at ERROR, so
	##LOG_LEVEL=CRITICAL -- which the add-on offers in its own dropdown -- raised
	##KeyError here, outside the try below, and killed the daemon before it ever
	##reached the broker.
	logger.debug('Loglevel set to ' + logging.getLevelName(logging.getLogger().getEffectiveLevel()))
	
	
	##Apply the config, then if arguments, override the config values with args
	config = read_config(config_file_path)

	
	
	##Print verions
	if args.version:
		print ("Monitor Version: %s, Class version:%s" % (softwareversion,ac_db_version.version))
		sys.exit()
	
	##Mqtt Host
	if args.mqttserver:
		config["mqtt_host"] = args.mqttserver
		
	##Mqtt Port
	if args.mqttport:
		config["mqtt_port"] = args.mqttport
	##Mqtt User
	if args.mqttuser:
		config["mqtt_user"] = args.mqttuser
	
	##Mqtt Password
	if args.mqttpassword:
		config["mqtt_password"] = args.mqttpassword
		
	##Mqtt auto discovery topic
	if args.mqtt_auto_discovery_topic:
		config["mqtt_auto_discovery_topic"] = args.mqtt_auto_discovery_topic
		
	
	##Self Discovery
	if args.discover:
		config["self_discovery"] = True			
	
	if args.discoverdump:
		discover_and_dump_for_config(config)
		
	##Deamon Mode
	if args.background:
		config["daemon_mode"] = True			 
		
	##mmmm.. this looks dodgy.. but i'm not python expert 			
	AC = AcToMqtt.AcToMqtt(config)
	##Just do a test
	if args.test:			
			AC.test(config)
			sys.exit()
	
	try:				
		##Make sure not already running		
		stop_if_already_running()		
	
		
		logging.info("Starting Monitor...")
		# Start and run the mainloop
		logger.debug("Starting mainloop, responding on only events")
	
		##Connect to Mqtt
		AC.connect_mqtt()				
		
		if config["self_discovery"]:	
			devices = AC.discover()
		else:
			devices = AC.make_device_objects(config['devices'])
		
		
		if args.dumphaconfig:
			AC.dump_homeassistant_config_from_devices(devices)			
			sys.exit()

		
		
			
		##Publish mqtt auto discovery if topic  set
		if config["mqtt_auto_discovery_topic"]:
			AC.publish_mqtt_auto_discovery(devices)			
	
		##One loop
		do_loop = True if config["daemon_mode"] else False

		##start() only paces the loop while the map is empty; once one device is up
		##it returns in well under a second, so the recovery pass needs its own
		##clock or a dead unit gets hammered several times a second. Starting one
		##interval out because the devices absent right now are exactly the ones
		##make_device_objects just exhausted its attempts on.
		recovery_interval = config["update_interval"] or 1
		next_recovery = time.time() + recovery_interval

		##Run main loop
		while do_loop :
			running = True

			##ponytail: recovery runs on this thread, so each still-offline unit
			##blocks polling for ac_db's 10s socket timeout. Deliberate -- start()
			##iterates this same dict, and filling it from a background thread
			##would trade a bounded delay for "dictionary changed size during
			##iteration". If the delay ever matters, give ac_db a shorter
			##connect timeout for the recovery path rather than a thread.
			if not config["self_discovery"] and time.time() >= next_recovery:
				if recover_missing_devices(AC, config, devices) and config["mqtt_auto_discovery_topic"]:
					AC.publish_mqtt_auto_discovery(devices)
				##Timed from the END of the pass. Timed from the start, a pass that
				##took longer than the interval would leave the next one already
				##due, and recovery would run back-to-back forever.
				next_recovery = time.time() + recovery_interval

			AC.start(config,devices)

			touch_pid_file()
		
		running = False
	except KeyboardInterrupt:
		logging.debug("User Keyboard interuped")	
		
	except Exception as e:								
		
		logger.debug(traceback.format_exc())			
		logger.error(e)
		
			
	finally:
		##cleanup
		stop()
			

				
if __name__ == "__main__":	
	start()
