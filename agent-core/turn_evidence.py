"""Conservative output checks for incomplete visual work and failed mutations."""

import re


_ALL_IMAGES = re.compile(
    r"(?:全部|所有|每一?张|都|全).{0,12}(?:看完|看过|读完|识别完|分析完)|"
    r"(?:看完|读完|看过|分析完).{0,10}(?:所有|全部|每一?张)|"
    r"(?:reviewed|read|seen|analyzed|inspected) (?:all|every)\b",
    re.I,
)
_DONE = re.compile(
    r"^(?:好的[，, ]*)?(?:已(?:经)?(?:全部)?(?:完成|成功|修复|写入|修改|保存)|搞定了|任务完成|done\b|completed\b)",
    re.I,
)


def usable_visual_response(response):
    text = getattr(response, "content", None)
    if (
        not isinstance(text, str)
        or not text.strip()
        or getattr(response, "tool_calls", None)
    ):
        return False
    if getattr(response, "finish_reason", None) in {
        "length",
        "content_filter",
        "error",
        "cancelled",
    }:
        return False
    return not re.search(
        r"^(?:抱歉[，, ]*)?(?:我)?(?:无法|不能|没有办法)(?:查看|看到|读取|访问|识别)(?:这|该|所|图)|^I (?:cannot|can't) (?:see|view|access) ",
        text.strip(),
        re.I,
    )


def checked_reply(text, *, incomplete_images=False, failed_mutations=False):
    if incomplete_images and _ALL_IMAGES.search(text):
        return "本轮没有足够证据确认全部图片已看完。请以实际批次记录为准。"
    if failed_mutations and _DONE.search(text.lstrip(" *#")):
        return "本轮有操作失败或结果未能验证，尚不能确认任务完成。"
    return text


def record_native_images(request, images, response, model):
    """Fingerprint only actual current-message image blocks, without reopening files."""
    import base64
    import hashlib
    from host_scope import HostScopeError
    from paths import PathError

    request["native_recorded"] = True
    rows = request.setdefault("receipts", [])
    for ref in request.get("native_refs", []):
        if ref not in images:
            continue
        try:
            path = (
                request["paths"]
                .resolve_under_agent(ref, must_exist=True)
                .resolve(strict=True)
            )
            if request.get("directory_root") is None:
                request["directory_root"] = path.parent
            root = request["directory_root"]
            digest = hashlib.sha256(
                base64.b64decode(images[ref].split(",", 1)[1], validate=True)
            ).hexdigest()
        except (OSError, ValueError, IndexError, HostScopeError, PathError):
            continue
        rows.append(
            dict(
                path=path.relative_to(root).as_posix()
                if path.is_relative_to(root)
                else ref,
                status="responded" if usable_visual_response(response) else "failed",
                batch=0,
                model=model,
                sha256=digest,
            )
        )


class ExecutionEvidence:
    """Turn-local facts only. Never quote file contents, shell input or tool output."""
    writes = frozenset({'write_text', 'patch_file', 'append_text', 'create_file', 'append_file',
                        'create_directory', 'rename_entry', 'search_replace'})
    boundaries = frozenset({'host_execution_unauthorized', 'permission_denied', 'confirm_rejected',
                            'cancelled', 'canceled', 'timeout', 'timed_out', 'rejected'})

    def __init__(self, request=''):
        from ordinary_auto_verification import requests_no_automatic_tests
        self.opted_out = requests_no_automatic_tests(request) or bool(re.search(
            r'(?:不要|不用|别|禁止|暂不|先不)\s*(?:运行|执行|跑)|\b(?:do not|don\x27t) (?:run|execute)\b', request, re.I))
        self.changed = set()
        self.readback = set()
        self.commands = []
        self.test_status = None
        self.failure = ''
        self.blocked = False
        self.preview = False
        self.visual_statuses = []
        self.static_entry = False
        self.visual_opt_out = bool(re.search(r'(?:不要|不用|别|禁止|暂不|先不)\s*(?:截图|视觉|打开浏览器|外发)|no screenshots?', request, re.I))

    def observe(self, name, args, result):
        from tools.builtin.run_evolved import coalesce_tool_arguments
        data = result.data if isinstance(result.data, dict) else {}
        if name == 'run_evolved':
            name, inner = args.get('tool_name'), coalesce_tool_arguments(args)
        else:
            inner = args
        if not isinstance(name, str):
            return
        if not result.ok:
            code = str(getattr(result.error, 'code', ''))
            details = getattr(result.error, 'details', None) or {}
            if code in self.boundaries:
                self.blocked = True
                self.failure = '遇到授权、拒绝或中断边界，停止对应操作，说明阻塞；不要绕过或重放。'
            elif not self.blocked:
                if (details.get('applied') or details.get('write_state') in ('unknown', 'applied_unledgered')
                        or details.get('side_effects') in ('unknown', 'possible', True)):
                    self.failure = '副作用不确定，先只读核实，不重复执行。'
                else:
                    self.failure = '根据失败回执检查参数、路径或环境；在授权内尝试不同方案，避免原样重试。'
            if name == 'run_command' and type(details.get('exit_code')) is int:
                self.commands.append(details['exit_code'])
            return
        if args.get('dry_run') or inner.get('dry_run') or data.get('dry_run') or data.get('skipped'):
            self.preview = True
            return
        path = data.get('path') or inner.get('path')
        if name in self.writes and isinstance(path, str) and path:
            if path.lower().endswith(('.htm', '.html')):
                self.static_entry = True
            if path.lower().endswith(('.htm', '.html', '.css', '.js', '.mjs', '.svg')):
                if self.visual_statuses and self.visual_statuses[-1] == 'analyzed':
                    self.visual_statuses.clear()
            self.changed.add(path)
            self.readback.discard(path)
            self.commands.clear()
            self.test_status = None
        elif name in {'structured_test', 'verify_related_changes'}:
            status = data.get('status')
            self.test_status = status if status in ('passed', 'failed', 'blocked', 'timeout') else 'unknown'
        elif name == 'read_file' and isinstance(path, str) and path in self.changed and data.get('exists') is not False:
            self.readback.add(path)
        elif name == 'run_command' and type(data.get('exit_code')) is int and not data.get('background'):
            self.commands.append(data['exit_code'])
        if not self.blocked and (name in self.writes or name == 'run_command'):
            self.failure = ''

    def observe_visual(self, result):
        """Record only whether a screenshot was actually analyzed, never its content."""
        if not isinstance(result, dict):
            return
        status = result.get('status')
        if status in {'analyzed', 'not_analyzed'}:
            self.visual_statuses.append(status)

    def summary(self, *, web_available=False):
        facts = []
        if (self.static_entry and web_available and not self.visual_statuses and not self.opted_out
                and not self.visual_opt_out and not self.blocked and not self.failure):
            facts.append('静态网页交付前，页面资源写好后优先调用 verify_local_web，path 填刚写入的 HTML 路径，screenshot=true。无需启动服务。命令测试和尺寸检测不能代替截图验收。根据视觉反馈修复并复查，拒绝外发后不要重试')
        if self.visual_statuses:
            if self.visual_statuses[-1] == 'analyzed':
                facts.append('本轮浏览器截图已获本次单独授权并取得视觉模型回执；仅代表截图所见，不证明交互或功能行为')
            else:
                facts.append('本轮浏览器截图没有完成视觉模型分析；不得声称已通过视觉验收')
        if self.changed:
            facts.append(f'改动目标{len(self.changed)}个，随后回读{len(self.readback)}个')
        if self.test_status:
            facts.append('定向验证回执=' + self.test_status)
        if self.commands:
            facts.append('最近前台命令退出码' + str(self.commands[-4:]) + '，仅以对应输出判断验证范围')
        elif self.changed and not self.test_status:
            facts.append('最近改动后暂无前台命令退出码，回读不等于测试通过')
        elif self.preview:
            facts.append('预览或跳过不算执行')
        if self.failure:
            facts.append(self.failure)
        if self.opted_out:
            facts.append('遵守用户的运行或测试限制，不主动追加验证命令')
        elif self.changed and not self.commands and not self.test_status and not self.blocked and not self.failure:
            facts.append('交付前按用户目标判断是否需要验证。可安全验证时主动做最小相关检查，失败按证据修复再验证；不运行不可信脚本。无法验证要说明原因')
        return '[本轮回执] ' + '；'.join(facts) if facts else ''
