"""Project bindings to profiles selected by the canvas owner."""
import json

import tornado.web

from backend.workspace import ID, PrivateHandler, owned


def load(config, project_id):
    if not config.get('cloud_mode') or not project_id or not ID.fullmatch(project_id):
        return {}
    path = config['data_dir'] / '.canvas-resources' / (project_id + '.json')
    return json.loads(path.read_text()) if path.is_file() else {}


def selected_generation_keys(value, ids):
    if not ids:
        return value
    from backend.inference import enabled_ids

    enabled = [key for key in enabled_ids(value) if key in ids]
    active = value['active_key_id']
    return {**value, 'keys': [profile for profile in value['keys'] if profile['id'] in ids],
            'enabled_key_ids': enabled, 'active_key_id': active if active in enabled else next(iter(enabled), None)}


class CanvasResourcesHandler(PrivateHandler):
    async def prepare(self):
        await super().prepare()
        project_id = self.path_args[0]
        if not self.settings['config'].get('cloud_mode') or self.collaboration_project != project_id:
            raise tornado.web.HTTPError(404)
        if self.user['user_id'] != self.owner:
            raise tornado.web.HTTPError(403, reason='仅画布所有者可以管理共享资源')
        await owned(self.projects, project_id, self.owner, 'project')

    def options(self):
        from backend import cloud_storage, inference, management

        config = self.settings['config']
        generation = inference.load_keys(config)
        reports = management.load(config)
        storage = cloud_storage.load(config)
        return {
            'generation_keys': [{'id': key['id'], 'name': key['name'], 'enabled': key['id'] in inference.enabled_ids(generation)}
                                for key in generation['keys']],
            'management_keys': [{'id': key['id'], 'name': key['name'], 'enabled': key['id'] in inference.enabled_ids(reports)}
                                for key in reports['keys']],
            'storage_profiles': [{'id': identifier, 'name': profile.get('name') or profile['provider']}
                                 for identifier, profile in storage['profiles'].items()],
        }

    async def get(self, project_id):
        self.finish({'bindings': load(self.settings['config'], project_id), **self.options()})

    async def post(self, project_id):
        from backend.inference import save_keys

        config = self.settings['config']
        data = self.data()
        ids = data.get('generation_key_ids', [])
        management_id = data.get('management_key_id', '')
        storage_id = data.get('storage_profile_id', '')
        if (not isinstance(ids, list) or len(ids) > 30 or any(not isinstance(key, str) for key in ids)
                or not isinstance(management_id, str) or not isinstance(storage_id, str)):
            raise tornado.web.HTTPError(400, reason='画布资源配置格式不正确')
        async with self.settings['inference_manager'].lock, self.settings['storage_lock']:
            options = self.options()
            previous = load(config, project_id)
            generation = {key['id'] for key in options['generation_keys'] if key['enabled']}
            generation.update(previous.get('generation_key_ids', []))
            management = {key['id'] for key in options['management_keys'] if key['enabled']}
            management.add(previous.get('management_key_id', ''))
            storage = {profile['id'] for profile in options['storage_profiles']}
            storage.add(previous.get('storage_profile_id', ''))
            if not set(ids) <= generation or (management_id and management_id not in management) or (storage_id and storage_id not in storage):
                raise tornado.web.HTTPError(400, reason='请选择可用的生成 AK、管理 AK 和云存储配置')
            bindings = {'generation_key_ids': list(dict.fromkeys(ids)), 'management_key_id': management_id,
                        'storage_profile_id': storage_id}
            directory = config['data_dir'] / '.canvas-resources'
            directory.mkdir(mode=0o700, exist_ok=True)
            save_keys({'data_dir': directory}, bindings, project_id + '.json')
        self.finish({'bindings': bindings, **options})
