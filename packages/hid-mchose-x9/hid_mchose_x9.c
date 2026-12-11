// SPDX-License-Identifier: GPL-2.0-only
#include <linux/completion.h>
#include <linux/hid.h>
#include <linux/module.h>
#include <linux/power_supply.h>
#include <linux/workqueue.h>

#define X9_REPORT_ID 0x55
#define X9_READ_BATTERY 0x65
#define X9_REPORT_SIZE 64
#define X9_OFFLINE (-1)

struct x9_device {
	struct hid_device *hid;
	struct power_supply *battery;
	struct power_supply_desc desc;
	struct delayed_work poll;
	struct completion reply;
	u8 *request;
	int received;
	int published;
};

static enum power_supply_property x9_properties[] = {
	POWER_SUPPLY_PROP_MODEL_NAME, POWER_SUPPLY_PROP_SCOPE,
	POWER_SUPPLY_PROP_PRESENT, POWER_SUPPLY_PROP_ONLINE,
	POWER_SUPPLY_PROP_CAPACITY, POWER_SUPPLY_PROP_STATUS,
};

static int x9_get_property(struct power_supply *battery,
			   enum power_supply_property prop,
			   union power_supply_propval *value)
{
	struct x9_device *x9 = power_supply_get_drvdata(battery);
	int sample = READ_ONCE(x9->published);

	switch (prop) {
	case POWER_SUPPLY_PROP_MODEL_NAME:
		value->strval = "MCHOSE X9";
		break;
	case POWER_SUPPLY_PROP_SCOPE:
		value->intval = POWER_SUPPLY_SCOPE_DEVICE;
		break;
	case POWER_SUPPLY_PROP_PRESENT:
	case POWER_SUPPLY_PROP_ONLINE:
		value->intval = sample != X9_OFFLINE;
		break;
	case POWER_SUPPLY_PROP_CAPACITY:
		if (sample == X9_OFFLINE)
			return -ENODATA;
		value->intval = sample & 0xff;
		break;
	case POWER_SUPPLY_PROP_STATUS:
		value->intval = sample == X9_OFFLINE ? POWER_SUPPLY_STATUS_UNKNOWN : sample >> 8;
		break;
	default:
		return -EINVAL;
	}
	return 0;
}

static int x9_raw_event(struct hid_device *hid, struct hid_report *report,
			u8 *data, int size)
{
	struct x9_device *x9 = hid_get_drvdata(hid);
	int status, sample = X9_OFFLINE;

	if (size < 4 || data[0] != X9_REPORT_ID || data[1] != X9_READ_BATTERY)
		return 0;

	/* BLK response: report ID, command, percentage, wireless state. */
	switch (data[3]) {
	case 2: status = POWER_SUPPLY_STATUS_DISCHARGING; break;
	case 3: status = POWER_SUPPLY_STATUS_CHARGING; break;
	case 4: status = POWER_SUPPLY_STATUS_FULL; break;
	case 26: status = POWER_SUPPLY_STATUS_UNKNOWN; break; /* asleep */
	default: return 0;
	}
	if (data[3] != 26 && data[2] <= 100)
		sample = (status << 8) | data[2];
	WRITE_ONCE(x9->received, sample);
	complete(&x9->reply);
	return 0;
}

static void x9_poll(struct work_struct *work)
{
	struct x9_device *x9 = container_of(to_delayed_work(work), struct x9_device, poll);
	int sample = X9_OFFLINE;
	int ret;

	reinit_completion(&x9->reply);
	ret = hid_hw_output_report(x9->hid, x9->request, X9_REPORT_SIZE);
	if (ret == -ENOSYS)
		ret = hid_hw_raw_request(x9->hid, X9_REPORT_ID, x9->request,
					 X9_REPORT_SIZE, HID_OUTPUT_REPORT, HID_REQ_SET_REPORT);
	if (ret >= 0 && wait_for_completion_timeout(&x9->reply, msecs_to_jiffies(1500)))
		sample = READ_ONCE(x9->received);
	if (sample != x9->published) {
		WRITE_ONCE(x9->published, sample);
		power_supply_changed(x9->battery);
	}
	queue_delayed_work(system_freezable_wq, &x9->poll, 30 * HZ);
}

static int x9_probe(struct hid_device *hid, const struct hid_device_id *id)
{
	struct power_supply_config cfg = {};
	struct x9_device *x9;
	int ret;

	x9 = devm_kzalloc(&hid->dev, sizeof(*x9), GFP_KERNEL);
	if (!x9)
		return -ENOMEM;
	x9->hid = hid;
	x9->published = X9_OFFLINE;
	init_completion(&x9->reply);
	INIT_DELAYED_WORK(&x9->poll, x9_poll);
	hid_set_drvdata(hid, x9);

	x9->request = devm_kzalloc(&hid->dev, X9_REPORT_SIZE, GFP_KERNEL);
	if (!x9->request)
		return -ENOMEM;
	x9->request[0] = X9_REPORT_ID;
	x9->request[1] = X9_READ_BATTERY;
	x9->request[2] = 1;

	ret = hid_parse(hid);
	if (ret)
		return ret;
	ret = hid_hw_start(hid, HID_CONNECT_DEFAULT);
	if (ret)
		return ret;
	ret = hid_hw_open(hid);
	if (ret)
		goto stop;

	x9->desc.name = devm_kasprintf(&hid->dev, GFP_KERNEL, "mchose_x9_%s", dev_name(&hid->dev));
	if (!x9->desc.name) {
		ret = -ENOMEM;
		goto close;
	}
	x9->desc.type = POWER_SUPPLY_TYPE_BATTERY;
	x9->desc.properties = x9_properties;
	x9->desc.num_properties = ARRAY_SIZE(x9_properties);
	x9->desc.get_property = x9_get_property;
	cfg.drv_data = x9;
	x9->battery = devm_power_supply_register(&hid->dev, &x9->desc, &cfg);
	if (IS_ERR(x9->battery)) {
		ret = PTR_ERR(x9->battery);
		goto close;
	}
	queue_delayed_work(system_freezable_wq, &x9->poll, 0);
	return 0;
close:
	hid_hw_close(hid);
stop:
	hid_hw_stop(hid);
	return ret;
}

static void x9_remove(struct hid_device *hid)
{
	struct x9_device *x9 = hid_get_drvdata(hid);

	cancel_delayed_work_sync(&x9->poll);
	hid_hw_close(hid);
	hid_hw_stop(hid);
}

static const struct hid_device_id x9_devices[] = {
	{ HID_USB_DEVICE(0x3837, 0x6045) },
	{}
};
MODULE_DEVICE_TABLE(hid, x9_devices);

static struct hid_driver x9_driver = {
	.name = "mchose-x9",
	.id_table = x9_devices,
	.probe = x9_probe,
	.remove = x9_remove,
	.raw_event = x9_raw_event,
};
module_hid_driver(x9_driver);

MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("MCHOSE X9 wireless headset battery reporting");
