"""Render Web Service에서 python bot.py 로 시작한다."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import time
import sys
from contextlib import AsyncExitStack
from pathlib import Path

import aiohttp
import discord
from aiohttp import web
from discord import app_commands

# ACADEMY_ROOT
APP_ROOT = Path(__file__).resolve().parent
BUILD_MODE = "모듈형"
# ACADEMY_READY
# R26 호환 경로. 정상적인 패키지 폴더의 수정본에는 손대지 않는다.
# 값은 배포한 R26 파일 지문과 교체 가능한 이전 기본 파일 지문이다.
_MODULES = {
    "actions.py": ('75314ca6df5a9544636dc8cc388cbdc05637283e5cbf24ae4e2cd09ccb9789aa', ('10ff480f17ee39cf4bd1d7ce1c3538a812102389426feb9319c419ba9141c9d5', '8113a89dd189f85de19f4c10f6ba0c4b87be9a097f6150b44edf9c901dec1fb3', '8849c79dd64feb5e0d5b32aadd40dbfd5169de1c7f02ac5969514268aad67965', '89bff2cfe25dc772d2a30f41ea5a5546801f64f07a1328a609451d3d1de57a3f', 'bd28d857af4a9250706378a0e16c66cf24b1b31c716894239a725e9d95537f2b', 'ee03e842e5dbbbe7abcd3b11c4e22787509fa85c3cf231ea7727203e3f9906d8')),
    "answer_sources.py": ('e7fb6ab357f407426125cd1d04ce59475e11595a3b666ecaaa5b63fa0e22553e', ('3d6ddd816c81d822e40ed64d66aad551278d02762887599dfbd5776c1977392e', '987963939e0edbe590da85767629ad198726862d0dc31b6ed37490ce8d6cc03b', 'd0cfab980de298a337c85ea1cd5ab65ffede0497fc31a669fe9d09bcf01b272d', 'f21b278cd5e31337b51b87db92eb3dbc1df81ee6dc29bec7fde5c4ab87caf110', 'feed70e3e53b950b426eef623549eccc908d1c707a8141094ff3285c8f726a8f')),
    "archive.py": ('3f0a2b7cf58eb24b175160434c0d6f3785ffe59274b1575c4601c167f528b2c8', ('b79cee8750dc8cadcf7933d505f998b3671dd151976ea63e5fceba471c6441ff',)),
    "audience.py": ('dfab11cf5d92f2affc8e32c93698bddfc6b5ca69503c588006a97fcb4785da10', ('b3e859d6c9886089acd74e0187f0336f7e5842183c3a0666cb5ff7375a0ab449', 'bf310a79a7f6ccf6dce3a594bfc3fdd0e656660f0921e44518131606362f50c0')),
    "autonomy.py": ('cf70aab143b8c4403098fa37b79166acfa00fa5c8b6f4f39d6892740cdd10350', ('6ae011f93304c201da1befe0e9983a1064abfb8f04464e124725e02729c5cd26', '7eb4ad57fef33e42163b34dc3e54663844ccfa901d3dee2cc2cd1a400204910a')),
    "blueprint.py": ('acbe8e6b919e8e6417bcaa6598d0385c0cad38f974e1e8fc625afb7b223e436a', ('817d495c674f9583ecad6894c559d47165004fd50d90346a9fbc9d7fc55afcc7', '94206a3c3de2712b4df64b685391ddf659ee65a9126d0ef0036f1485d0fc40b4')),
    "budget.py": ('a47c58fd5eacfacc03b56e9a60cef9bc790349f032312de89b7ac0d597c3fc5e', ()),
    "center.py": ('f8681f7d1a1e8811fe31c3567e5e243743598405a35bb3bc0bf5f69d1915d962', ('375b1d7fef9b838164ba10f9a0f2f7d78c29ab5da1aaed4a974921b7ac3cfbfd', '48a58003e7d58e8f60d2bef4af08185b366fb00f8c5981ce74e66d5870c960fb', '53733ef4c249a1954c9e5368b25687852a28a1bbc3c7c5de1ba397605758f3f0', '69d1e98d5581bb495c0243e7cd9ddee88201f0b32825fa60bdac8affe78bdafd', '94e11d800579343bc80037a88450412af635050dd4fda796b5714146ce676eae', 'aba402515bbb624e5ee2f51d91bc4425a372405d302638774a59793ce1c74f5c', 'b51de817de9e98561d48fa4a510cbb94ac25a775c26463c2df8c7e8a4522d3ef')),
    "commands.py": ('39e6730d57f3d014a211dbb5e737ce077d417f8b0cb58fedf3bc37fe8c79d30d', ('b87bfe9d5e915cbf0f2522b86fdb8e645816996fc581d9e1359a92b228598fb3', 'd0460c25a01e12f5eb99833e439a9840b8ac84505530935bb82c97ad7fa4e85f', 'd357958f8fda897bea2b587c64e0e6ae5a9e799864fc02b08da841ca9aac23c8', 'eae7eedc45425f811b020fbc582bcb524f10dbae8f59a07f87c02c1ae4056295', 'f8c9d893a2332b60a0d01ee99dfd448e5dc9b446a0927b6c89105b5ea9b64d5b')),
    "community.py": ('e68db42cee461d174622f1a6c82ed2cb2f580e322f1006b8223a7ad99d335149', ('47af33c7dead18c6563f784f1f1bb9113024f37494e57e7809ff949c4326e85d', '8af744645537abe011f73ea504c8516c5a3a59ebba5d69ea7662904c32fe1b21')),
    "console.py": ('5b378ce2e1d5b2f707e8c3f92c8e3d3f5578cdcb8f19d9b7aa58668b8e4cccf1', ('8aa0ac4911aaedfe4bc12aa110dd3064e7d7ba4098afc05d80115f623e1e8e07',)),
    "daily.py": ('c0e67429e765af6184d30d2fc84b1039bbdfd016bbcd99cbae23a9219ec67e41', ('068885142c642822cef3e85f36b32f32f285ecaa7f78687a3bcd797d8928e700', '2ae91272a2bb9e72fe725b335efdecf74b0d29d2fd8bd78eb50e86d6b87fe1fe', '452bb2b452af49090fd2aaa9d4257953ad2391a7b3ff38c9ee76596ec9c5b80c', 'e1e79f8138a8e0ef1eaf577a0f5975d080e39c3e5e22e8b40d1b8e7b4cbe4f13')),
    "discovery.py": ('f1e99edf5c8e5a266722011c46da7231559b05720ce572bc48ab9e826ccf074f', ('4482d12cd779a1d069f1cc6f10a863cf136ee47775e75bb6dbd7bae75c701394', '8161f8cc1d26de597fd1a6a744ee5ffe4d6475c2dd0a0fa8b48c70d6404d1c87', '8850d19faf55887b365c237085ae8f1fdbba5f39694d6421583e090034f5d7bc', 'a1170bc126e2a0166cf0db7dcdcd0701c4dafb0567ac40ad72db26b0a95fcee4', 'b5b52e6433547b9c8ab6a16a91641b45b41e8675ca2d65b890c40618533b3455')),
    "executor.py": ('5a3e631cc7c8977e25ecab4b276077b5082d981d88e0a800a5c12f4b1eac1f62', ('23d7e291cd9281a632a683df54d26670d5b20a030b614f1656bbc67d28764278',)),
    "forums.py": ('c797880f0b4e7e85b8b03df8e8a4989a2415c26aad575299f58310e9a7843453', ('1dcb4ad92457085359505f976d8846198c7990341d32ab864168be965dab7a30', '3e40e6b633f2f2340168f9bdf474ce16074d9084794a67127b412f0c2564368f', '6f95a4f168d7cc524533ad075a8c52c6fb8af6284ba7da72c6447709eb40af8a', 'baa7a6e651c117f2bfefaf411d269cfed84260354a187fe1ea0fbfdfbb5fadb4')),
    "handbook.py": ('52f41fd847aa108604fe31f017e42e316c4012cc3955d6811a01e3d58b007cc4', ('23a7690b9cd0b3274a2a82d1ae1be858989571900994480f7e4a4110a25fa497', '492cb5641dc8cc6b5a0d967bdc080354f18dfc2eb01237902f6647b02959a02a', '74026711571f6ac1ff3dd6756eb04e2b7bdf9de804e940ff1d5cec22fa62b993', 'a0f04fbdb849151d00a1bd1b6fe3d45f7c154633d8b5aefcd9e68d6ae2b1120d', 'f0fd13fde73702248d926511a12d1c1b8632d3d694d8331030d979faf3420bdc')),
    "history.py": ('9473f9c48c685f811d08f70884eef66dfe2a4d4c753b094b18e87d2e4ea91d46', ('3f298cfaae50352a8b2a33bf649edcd226b2d349e8af4c0884d8967f4da960f1', '61afedbcd2a3190149f0dd4db63c22b96fe486543bb706651fcbf787c5540912', '8a0031291d2c32daec4dc10ba946a4a91331d61876598787930d04e14e327dec', 'd9889020327304f15d3b0b2108db62708bf302fc3277449c19399d702d4f5a11', 'e77955aee9efacf8928bc8d64206d0cd148eb603e81d0c215ce716a53b4a5961')),
    "indexer.py": ('4b3d34efe8ab6d79b86694869685f681e1d434ebead640bb52be406986510f77', ('b63cf07335cc072a5dda7335690eaafb050a2fdebfd2b4c572ed9fe13ddada82',)),
    "intent.py": ('24a2acc7c721bfda92a51de331fb415719c4e6473cdf2ea58fa14324720d40e2', ('df6229cdb8535d5d288c9884c536059c807f4f0290d32ce482899d3083db6257',)),
    "investigate.py": ('b5851eddc7e37750ce7c21f9204ec4957b271d380a50f11dd836353e2f14351d', ('16d21033785b9ad7cebc14a37e5f88b2674dd042267dac2e4b2b1582a2afb164',)),
    "knowledge.py": ('3d69d8db1955f7a633ee869e1e0ba00d83385bff767b5fdaf61a6addcf55565f', ('3c680834631c71edd0b5a147a93a02ce037224ecbe351025634aed182616c739', '7b329cadcf93023ee5933154a70adf89b90684e1909627bbeaceae9b7e86b7ff', 'a2a65e067225e2c92ce165565eb5e0a25176eae8b0aa524bb3157ebd30ba3d32', 'ac3cbd6b7f008ad36e9c95958ac4e97bfb7af87dfe402ac89cd5dddaaf1f270e', 'c05377d8deec326ad0751106f5fce6641863238282617513c0ed9fa9c4055c74', 'c410a043c683ca3d3fe6a7aa9e23897fecb4c44593647c2ae58993198253d0c4', 'ec4684b8f6aeeb1a364cd96dd85ff1c14b5ef8e8669d48abea33e038fdb62248', 'ff492d1c9d96b30d7490bd8388cd4cc56b75b551653d2938f84ae70dd144971b')),
    "ledger.py": ('39fa439ee281d340319bd57179d07335917ee28fc064d764eae4aa909e22ac74', ('3eb9717dc885fca1a653077d9b0801d18528d465359d293229ff31f8070a9967',)),
    "membership.py": ('1a837b4fe5d1529554778a0eb4c67d69d880cb2cb2ed6a9ecdb2161b81d424e9', ()),
    "models.py": ('e835fbbe19eb4a428354b7b7b655efe79c68a1180a626b133bb4aa3e38972494', ('2840f33cbab77270a4db6be0a464406f0df2c980528a0e4077b9c7931fa72ed7', '32d2bea1210dc1f6879520a537ce83e8b2ad06822c999f5a449b8d44d0f15d84', '35af9455fd19a0aa845d573fad84466441ff912f3ab616929761d9ad4e163597', '4373d0208da60114ca8720cd0a7270769f2cb0a569f54f176358ee7bdec99366', '62e76a9642805ae67f24a63f54b2336de3ac3f9d1f0785cee69bc50f3c426960', 'e4efadad45e9c9c1da29f524aae3af90e84f11b965aa5f03d8f0cd2345138049', 'ff00c63e07cdc44fefa85bc820cf0f1b73e5fa6cb2141186ea474646029bf971')),
    "moderation.py": ('5c9fe45b39cf154e84dc1e530adb5e3d355df6ef8c49a8ae6ea0b020a5516798', ('c771c69284a68697c108d8d556532495fb8c21352780e50334a68c10d51b212f',)),
    "outreach.py": ('8930de63678448dc0e39f7f83e26a333cac9106b7a0e510cf2efb7783e9554fe', ('02346d2647278ceedfa0ef487652d7ba7eb1190e443b55d75b4133f60a1a4cf4',)),
    "policy.py": ('cb28f5cf777c8b4c0780a360f1fedeac91175fcffb157237221ac5d74003608e', ()),
    "proposals.py": ('b59a8ecb4c57f944de3c8a3b229f4e275753e778eeb7cdfc0cb0dc7f0bece3e4', ('531a8a22e31c76fe41d42be1750ce0f7afa44a30d0e47d2e7bfc706ce199ca3b', '6f791d70bca735a6cd1888e49ae39f5df5765e5889a270ef6fc3475ebccfdd6c', '7c765ba3c5a9c51ddef708a74b227946e776e96b394f0fc47ca1ca0c066ee5d2', 'e3d162986f3b2308dfcb83564114cf2dda85ba85ebe2745627ff35cdadd85395')),
    "publishing.py": ('ce07c8fb2a89eaf17a658fab6e83f59bc33e8dd4989f508ff3e480ece1ed6314', ('2134fef6b2ef30adc198d4d8d1a6edde9f62a50b477ce187f71c37c12281993a', 'b72b99e3617c11b9b5a3e59e22f2b9528fc5c077b939d7bcb6e999632eded894', 'c997dac6e0f65c131ea37e2aa82df24fcdc331ca5d1225752817ba7d97430698', 'd49de2669a99ce3c8b02ee7e6da65bfb801a5132411373462a3fbe5993a68df8')),
    "quarantine.py": ('aa82271aeba5c319ad6e528a03cd03fdb9e49519b793477a8575cdef9f7efa9d', ('802c5bf67ead30f00994554f436289e44bb1696b7ed56f59d7c71b2354f01fbc',)),
    "relevance.py": ('13fd69083a64fc0638b6d07b54b5e0d556f5a3b08ecf5563f2ba5932cbdb2467', ('28314e69606daa40278d88ce63ec98392fb52339dd188edb8943d7d80fea3ef7', '9920d63ccc60218d5ebf4ed999babf0a018da230942535a17118c5288e5512fb', 'cbba9013537a3e3312b91dcb49a9aaefdff22e68a254552f42ede5f915fbbc56', 'de81dc913f70c5f84cf6b2dc667c0aad8c093c5456e65c2cf8dfcd4861774147')),
    "replies.py": ('ae5eda3a366db95e5696cd3711032ff1429980dd1e0c9d346693d3b199fac1bd', ('7afd8009abb6bafe50d97edea8cbbe59bb234d46b591acc17badbe74eb036780', '85d1eeede6cb72e88eb0d789af91076e6191ef68bdbec4e2d86631f3ddbaf399', 'b0583fb8b0670304171ea733b63a5975c11a19b6fe77c3c5fb6955b581fabb89')),
    "research.py": ('0c09d8dd86335247dcd45a19f779ed7e5d006d56a2ca7db55ff2d57979d29864', ('f87eeca0aa3b9c4196235fb9def887289bdcd161415360c540255d11b4ed95d3',)),
    "routing.py": ('2f2b2c13b4c351a21868abe88240dc1f6b36c17935a38acb4e33a8ec68b7c1b8', ()),
    "runtime.py": ('e4842850e6d138a7953bb9a15dc1285958aedb64516630a1785cb4f94bea353f', ('13ec63e9b2d68d62313616a1e5dd6e48d11276f78be0a54c2933d49d4f9114b6', '204bb6d18221e8af813a0dcaf1830c5dd4ae95b98886bcb4cb02fc7c5f039a0a', '539b664ec435a1071972ba694f5af768b34278974b8bf324855c49fa53562a27', '604d168560f35142d63738f8bce754d60122eed73af56818d30aca296266cd5a', '6fcc78de8919d836b0133971200d3d3ced2bb83fb7be80b566b864c5e6825e5e')),
    "support.py": ('96f32ef10d3605c91b95b33d22b75854f79fd262417858d1c3b4fd32f779d873', ('0da4355a48c0465cd8eb0568572e62b205bfd1fad057147a47fe2ed518f2cb87', '1663ae02d4305c36df009250275aba45cb3d5e7d7735e0d1788e750ae756a58e', '2aa3e286a02591a9f73b47afef26ac34ddae544215ca77e0bf9f8c050b6c8335', '6c9b566b635d7be00d609f59e7f1b6f646f556c0f6935b6b811975bbebe20ee4', '83be5cf0e176353009fcbe3ed3ce0ee182436e2c60a8c8a2bc8bfb2c71423b32', 'dbc729dd09b9208ab3a2a2769925b14793d6df651cb6a8a285a54fbb3b6d7cba')),
    "targeting.py": ('bdbfecfd6fffea222c1740a4aa7bb448233e7702ab7ac50dd9581ab38813bbb2', ()),
    "thread_search.py": ('6e11fd8aeb2cb1a066b2b18bdc27bbd0e572f556c5564490ab919871e7246edd', ('33f2ae771eefe659826f9909b628bea27c1c7fc2e7c25024135e70fa6d26f410', '7d5490a6b5ed19035853ac9cb6eaffbd14255dfd21bce26834dfd3dbf814cfb3', '80269116db6f83ca6797ff0ddaec03a01545461d8499253483b0214144c34d2e')),
    "tickets.py": ('4367e2ed91cdaf82510c54d6560e1c1af4864859732821849d27be254ff90e19', ('040729bbf1df8faf0e7401baa36843bde174a937c413837322d911a4a6a98c63', '26dce45bb32c88c2e909e00bf6bc37572c4b4cf883482303f38bacf2b59af4d3', 'd5253ac6c2db65a437f72ef2179aee5f40be11c123779469038eb1a8d22a9524')),
    "topics.py": ('78279efaf178a75f8642031ac0cd17f5125de0ce834360cb22af33173c3d5a2e', ('5192aa65aaf49d00833cb5ae8daa3c4662ae8e879d4d6765877adf8a44262211', '95af30b2d14b0bd1b087243ab454ee095129b79d79bd42b175ba3f1a6d56bb95', '9a01657626b308318684236243fbce17cdeb26a6f8ba82ae1ace1930b74012a1', '9c07ada87edefeceb841f58ee6c34f65048b03d012fc828d2f33ed9158e5de1c', 'bc108acb819da8e16274053e91c8750a703f6e3bf2388dac8b20577cc193e987')),
    "trends.py": ('031d05e5f935e162ad7997c76f41b39a1ef71ab65c64cbe7df7b0f1c73d13f61', ('abb18eb07a1dd484aaf0055e5b9e212a708eebcbb00499ae947b559dd347e784', 'f476e21901f7e0f93516f8680683524815136f7b69f8120d8f68ce5b0a4bd359')),
    "ui.py": ('3b416e7b3138ab4bf9b201c274adb01238b9c591ab6c89969ccb2c00d2ada830', ('4f51b3cee4da7915d4b9f0edad440702331b7f4674bb48b89af8c9c7432855f1',)),
}

_ROLEPLAY = {
    "artwork.py": ('a0ff0e0bd749d773e19bac158b9d1e6684f15fa3ff903425985b1e1d7aa3908d', ('aef42fe2b0ff6c6d39c125579d55d9f7cd3dcb6af1600cfd62dc9775c88fa9c8',)),
    "bulletin.py": ('41e58df24eb9ca99f59942aa3f2befdd84081eec155d57cfac4970f12b69910e', ('286d9d22f0922a4c70039c0e41ab5175497a22850c10ea0fef5d88b4b4e39d15', '9c3098a3249d9a53ae855aabf5f04306e28ba4e07eda8188e2b5169cfdb697e9', 'bad48d47945cdbbad7cb5a7d6f42013675fe73919e7c4df4649ae9cec2bf404b', 'd6c685fba160f866a44fb25a95a83167cae121d76f32e0b7159e4a8a9e0345f5')),
    "event_ai.py": ('238a5c2bd260cb8d8a631dbf57937ab796e0548a18cda44e256811a8c29495de', ('9a5946c2b82d620faa382c8a7416d1050ed7f46949c17e3df4cc9f4b88f130dd', 'f4dbe75119e105ee2efcab114146af45305fc2a80b51332ca89a5fde8dad60aa', 'fc1f11a80716de9eba5c336f55152534581c0b29347590f1a59eb2883270e043')),
    "event_engine.py": ('31d88ceb377bc5d97e926746be8c389b9544b997d0a9ff99e195e3ef9fd68318', ('eebf06ab25547d740e29f73dbb5ac34906f54ff59db1c1669e3999a6ccaaf67f',)),
    "event_store.py": ('ae22797c9b528a15a5eb1dca2a620750e25ee26bf67777f3d71c9aa331055fdc', ('7714a0374e0a0e66dae673546452af7bdbfb51e17a9b74b850cd876506df6dec', 'e26d9f9dbe155fd1a12ca8df97303f48c531ff5b2eb4927c73ab947c4a8345fb')),
    "play.py": ('d345c30dad3144ea704c7b1df4aa135886dac2cf62749aca748bff2e3eea4afd', ('538c83a3c284b8110d624b503cd3e4681e9910c8039976added5c5ae178c01a8', 'b71e01806328ee73332a43ddd24c58408dc3b1d32b01225226ae4df401bc4f5f', 'b93af446e46747bd50fe14426ecb88d4e2e7103144c61fe48fe08765600f1cf3')),
    "providers.py": ('ac364ed22a14e5069a54fc5bf1383d0309066a191d2a5ebcaea7cb992c8fc057', ('86e7e9cb5895dce1332757a5aa9a84a95e7071e25269835af4458418f9114e9d', 'a2925f919aedb132c884c307a53ee5ac32b6517278332cff6808de33ffbf8e1f', 'b5e6eeccdb706a94d4275a7d3ef78250b91c1acd12fc07f95514900dcef4b299')),
    "scene_fx.py": ('99fdf4396c453da49654b1fd9abaae73ca9d8a6a46aa392b1c4feb9e443e509a', ('32d568531ab98545a6aee43c2fe31b83ef1be8b809c40a8246e10c9458e214a4',)),
    "story_hooks.py": ('86e92950061482b921c3911f1a7e897dfd54e825bdd33791b102f6cc7d315329', ()),
}

def _prepare_package(package, manifest):
    """배포 때 폴더가 중복되거나 평탄화된 경우 검증된 모듈만 보조 경로로 연결한다."""
    from hashlib import sha256
    from tempfile import TemporaryDirectory
    from zipfile import BadZipFile, ZipFile
    from zlib import error as ZlibError

    def digest(raw):
        clean = raw.removeprefix(b"\xef\xbb\xbf").replace(b"\r\n", b"\n").rstrip(b"\n")
        return sha256(clean).hexdigest()

    origin = APP_ROOT / package
    need = set()
    for name, (_, previous) in manifest.items():
        src = origin / name
        if not src.is_file() or not src.stat().st_size:
            need.add(name)
        elif previous and digest(src.read_bytes()) in previous:
            need.add(name)
    if not need:
        return None, set()

    recovered = {}
    locations = {}
    def consider(name, raw, location):
        if digest(raw) == manifest[name][0]:
            recovered[name] = raw
            locations[name] = location
            need.discard(name)

    # 저장소 전체를 import 경로에 추가하지 않는다. 숨은 폴더·가상환경·외부 경로는 제외한다.
    def directories(directory, depth=0):
        yield directory
        if depth >= 3:
            return
        for item in sorted(directory.iterdir()):
            if item.is_symlink() or not item.is_dir():
                continue
            if item.name.casefold().startswith((package, "academy_r26", "r26", "src")):
                yield from directories(item, depth+1)

    import re
    archives = []
    for directory in directories(APP_ROOT):
        if not need:
            break
        for item in sorted(directory.iterdir()):
            if item.is_symlink() or not item.is_file():
                continue
            local = re.sub(r"\s*\(\d+\)(?=\.py$)", "", item.name.casefold())
            if local in need and item.stat().st_size <= 128*1024:
                consider(local, item.read_bytes(), item.relative_to(APP_ROOT))
            elif local.startswith("academy_r26") and local.endswith(".zip"):
                archives.append(item)

    # ZIP이 풀리지 않은 채 올라간 경우에도 지정된 파이썬 파일만 읽는다.
    for archive in archives:
        if not need:
            break
        if archive.stat().st_size > 4*1024*1024:
            continue
        try:
            with ZipFile(archive) as z:
                for info in z.infolist():
                    local = info.filename.rsplit("/",1)[-1].casefold()
                    if local in need and info.file_size <= 128*1024:
                        consider(local, z.read(info), archive.relative_to(APP_ROOT))
        except (BadZipFile, OSError, RuntimeError, EOFError, ValueError, ZlibError):
            continue
    if not recovered:
        return None, set()

    from importlib import import_module
    module = import_module(package)
    holder = TemporaryDirectory(prefix=f"academy-{package}-")
    for name, raw in recovered.items():
        (Path(holder.name)/name).write_bytes(raw)
        print(f"INFO academy 모듈 위치 보완 · {locations[name]} → {package}/{name}", flush=True)
    # 기존 패키지 안의 상대 import와 지연 import도 같은 경로를 사용한다.
    module.__path__ = [holder.name, *module.__path__]
    return holder, set(recovered)


if __name__ == "__main__":
    commit = os.getenv("RENDER_GIT_COMMIT", "")
    suffix = f" · 커밋 {commit[:8]}" if commit and all(c in "0123456789abcdefABCDEF" for c in commit) else ""
    print(f"INFO academy Academy R26 · {BUILD_MODE} 시작{suffix}", flush=True)

_module_dir, _recovered = _prepare_package("operations",_MODULES)
_rp_dir, _rp_recovered = _prepare_package("roleplay",_ROLEPLAY)
if __name__ == "__main__":
    required = ("operations/moderation.py", "operations/interval.py", "operations/schema.sql", "roleplay/schema.sql",
                "prompts/npc.txt", "prompts/qa-example.txt", "prompts/qa.txt", "prompts/review.txt")
    missing = [p for p in required if not (APP_ROOT / p).is_file()]
    for package, manifest, fixed in (("operations",_MODULES,_recovered),("roleplay",_ROLEPLAY,_rp_recovered)):
        for name in manifest.keys() - fixed:
            path = APP_ROOT / package / name
            if not path.is_file() or not path.stat().st_size:
                missing.append(package + "/" + name)
    if missing:
        sys.exit("Academy R26 · 파일 없음 또는 대체본 불일치 · " + ", ".join(sorted(missing)) +
                 " · 현재 실행 중인 bot.py 옆에 패치의 operations 및 roleplay 폴더를 합쳐 주세요.")
    if not _recovered and not _rp_recovered:
        print("INFO academy 운영 모듈 · 기본 경로 확인 완료", flush=True)

from ai import AI, Notice
from discord_traffic import DiscordTraffic
from operations.runtime import Operations
from roleplay.recruitment import reaction
from roleplay.commands import Roleplay
from roleplay.events import Events
from roleplay.settings import Options
from rules import CHECK, TIERS, Rules
from service import NO_PINGS, Config, Service, author_comment, read_application

log = logging.getLogger("academy")


def error_text(exc: Exception) -> str:
    if isinstance(exc, Notice):
        return str(exc)
    log.warning(
        "요청 처리 실패 (%s, 코드 %s)", type(exc).__name__, getattr(exc, "code", "-")
    )
    if isinstance(exc, discord.Forbidden):
        return "디스코드 채널 권한이 부족해요. 운영진이 채널 보기, 메시지 기록 보기, 반응 추가, 관리실 전송 권한을 확인해 주세요."
    if isinstance(exc, discord.NotFound):
        return (
            "게시글 또는 첫 메시지를 찾을 수 없어요. 글이 삭제되었는지 확인해 주세요."
        )
    return "요청을 완료하지 못했어요. 다시 시도하거나 운영진에게 알려 주세요."


async def respond(interaction, message, *, personal=False):
    if interaction.response.is_done():
        await interaction.followup.send(
            message, ephemeral=personal, allowed_mentions=NO_PINGS
        )
    else:
        await interaction.response.send_message(
            message, ephemeral=personal, allowed_mentions=NO_PINGS
        )


class LevelButton(discord.ui.Button):
    def __init__(self, tier: str):
        super().__init__(
            label=tier,
            style=discord.ButtonStyle.secondary
            if tier == "오리진"
            else discord.ButtonStyle.primary,
        )

    async def callback(self, interaction: discord.Interaction):
        await self.view.choose(interaction, self.label)


class LevelView(discord.ui.View):
    def __init__(self, service: Service, command: discord.Interaction, rp: Roleplay):
        self.rp = rp
        super().__init__(timeout=120)
        self.service, self.command = service, command
        self.used = False
        for tier in TIERS:
            self.add_item(LevelButton(tier))

    async def interaction_check(self, interaction):
        if (
            interaction.user.id != self.command.user.id
            or interaction.channel_id != self.command.channel_id
            or interaction.guild_id != self.command.guild_id
        ):
            await respond(interaction, "검사를 신청한 사용자만 이 버튼을 쓸 수 있어요.")
            return False
        return True

    async def choose(self, interaction, tier):
        if self.used:
            await respond(
                interaction,
                "이미 선택한 요청이에요. 새 검사는 `/검사`로 시작해 주세요.",
            )
            return
        self.used = True
        self.stop()
        if tier != "오리진":
            try:
                return await self.rp.ops.school(interaction, tier=tier)
            except Notice as exc:
                return await interaction.response.edit_message(
                    content=str(exc), view=None
                )
        await interaction.response.edit_message(
            content="관리실로 전달하고 있어요…", view=None
        )
        try:
            result = await self.service.review(interaction, tier, publish=True)
        except (Notice, discord.HTTPException, OSError) as exc:
            result = error_text(exc)
        await interaction.edit_original_response(
            content=result, view=None, allowed_mentions=NO_PINGS
        )

    async def on_timeout(self):
        if not self.used:
            try:
                await self.command.edit_original_response(
                    content="선택 시간이 끝났어요. 다시 `/검사`를 입력해 주세요.",
                    view=None,
                )
            except discord.HTTPException:
                pass

    async def on_error(self, interaction, error, item):
        await respond(interaction, error_text(error))


class AcademyBot(discord.Client):
    def __init__(self, service: Service, rp: Roleplay):
        intents = discord.Intents.none()
        intents.guilds = intents.guild_messages = intents.message_content = True
        intents.guild_reactions = intents.dm_messages = intents.voice_states = True
        self.traffic = DiscordTraffic(rp.db, service.cfg.guild)
        super().__init__(
            intents=intents,
            allowed_mentions=NO_PINGS,
            max_messages=None,
            http_trace=self.traffic.trace,
        )
        self.service = service
        self.server = discord.Object(id=service.cfg.guild)
        self.connected = False
        self.tree = app_commands.CommandTree(self)
        self.tree.command(
            name="검사",
            description="검사 등급을 선택합니다. 자동 검사 결과는 이 게시글에 공개됩니다",
            guild=self.server,
        )(self.inspect_post)
        self.tree.command(
            name="질문",
            description="질문과 답변을 현재 채널에 공유해요. 개인 답변은 공개를 꺼 주세요",
            guild=self.server,
        )(self.ask)
        self.rp = rp
        rp.install(self.tree, self.server)
        self.events = Events(self)
        self.ops = Operations(self)
        self.tree.error(self.report_error)

    async def login(self, token: str) -> None:
        # DB의 과거 예약을 조회하지 않는다. 정상 로그인과 게이트웨이 시작은 각 한 번이다.
        self.traffic.logging_in = True
        self.traffic.login_limited = False
        try:
            await super().login(token)
            self.traffic.gateway_pending = True
        except (discord.HTTPException, discord.RateLimited) as exc:
            self.traffic.login_limited = (
                isinstance(exc, discord.RateLimited)
                or getattr(exc, "status", None) == 429
            )
            raise
        finally:
            self.traffic.logging_in = False

    async def on_raw_thread_delete(self, payload):
        # 캐시 밖의 보관 포스트는 on_thread_delete가 따로 오지 않는다.
        if payload.guild_id != self.server.id or payload.thread is not None:
            return
        await self.ops.index.remove_room(payload.thread_id)
        self.ops.kb.forums.forget(payload.thread_id, True)
        await self.ops.changed(payload.parent_id, mids={payload.thread_id})

    async def on_thread_delete(self, thread):
        await self.ops.index.remove_room(thread.id)
        self.ops.kb.forums.forget(thread.id,True)
        await self.ops.changed(thread.parent_id, mids={thread.id})
        if (
            thread.parent_id == self.service.cfg.forum
            and thread.guild.id == self.server.id
        ):
            await self.ops.application(thread.id, "deleted")
        if thread.id in self.service.manual:
            await self.service.clear_manual(thread.id)
        if scene := self.rp.engine.scenes.get(thread.id):
            await self.rp.engine.end(scene)

    async def on_thread_update(self, before, after):
        await self.ops.index.metadata(after)
        if before.name != after.name or before.applied_tags != after.applied_tags:
            self.ops.kb.forums.forget(after.id)
            await self.ops.changed(after.parent_id, mids={after.id})
        if after.archived or after.locked:
            if scene := self.rp.engine.scenes.get(after.id):
                await self.rp.engine.end(scene, self.rp.event_archive)

    async def setup_hook(self):
        await self.events.open()
        await self.ops.open()
        log.info(
            "이벤트 설정 로드 · 무료 %s · 지갑 %s · GPT %d종 · NPC 포럼 %d개",
            "켜짐" if self.rp.free else "꺼짐",
            "연결" if self.rp.db else "잠김",
            len(self.rp.clients) - int(bool(self.rp.free)),
            len(self.rp.opts.forums),
        )

    async def on_ready(self):
        self.connected = True
        self.events.ready()
        self.ops.ready()
        self.traffic.ready(self)
        log.info(
            "디스코드 연결 완료 · Academy R26 · 자동화 DB %s · /무료진단 사용 가능",
            "연결" if self.ops.pool else "미연결",
        )
        cfg = self.service.cfg
        for name, cid, expected in (
            ("FORUM_CHANNEL_ID", cfg.forum, discord.ForumChannel),
            ("STAFF_CHANNEL_ID", cfg.staff, discord.TextChannel),
            ("QA_CHANNEL_ID", cfg.qa, discord.TextChannel),
        ):
            channel = self.get_channel(cid)
            if not isinstance(channel, expected) or channel.guild.id != cfg.guild:
                log.warning("%s 값, 채널 유형, 봇의 채널 보기 권한을 확인하세요.", name)

        for forum_id in self.rp.opts.forums:
            if not isinstance(self.get_channel(forum_id), discord.ForumChannel):
                log.warning(
                    "NPC 포럼 ID %s 또는 채널 보기 권한을 확인하세요.", forum_id
                )

    async def on_disconnect(self):
        if not self.is_closed():
            self.traffic.gateway_pending = True
        self.events.idle_reads.clear()
        self.ops.kb.discovery.reset()
        self.ops.kb.checked.clear()
        if self.connected and not self.is_closed():
            log.warning("Discord 게이트웨이 연결 끊김 · 자동 복구 중")
        self.connected = False

    async def on_resumed(self):
        self.traffic.gateway_pending = False
        self.connected = True
        log.info("Discord 게이트웨이 세션 복구 완료")

    async def on_interaction(self, interaction):
        # 명령 처리는 CommandTree에 맡긴다. 사용자 입력값과 토큰은 기록하지 않는다.
        if interaction.type is discord.InteractionType.application_command:
            data = interaction.data or {}
            names = [data.get("name", "?")]
            while sub := next(
                (o for o in data.get("options", []) if o.get("type") in (1, 2)), None
            ):
                names.append(sub.get("name", "?"))
                data = sub
            log.info("Discord 명령 수신 · /%s", " ".join(names))

    async def check_post_change(self, thread):
        try:
            await self.service.edited(thread, self.user)
        except discord.HTTPException as exc:
            log.warning("수정된 글의 반응 확인 실패 (%s)", exc.code)

    def forum_thread(self, guild_id, channel_id):
        if guild_id != self.service.cfg.guild:
            return None
        thread = self.get_channel(channel_id)
        if (
            isinstance(thread, discord.Thread)
            and thread.parent_id == self.service.cfg.forum
        ):
            return thread
        return None

    async def on_voice_state_update(self, member, before, after):
        if member.guild.id == self.server.id and not member.bot:
            self.ops.center.voice(member, before, after)

    async def on_message(self, message):
        if not message.guild:
            if not message.author.bot and self.ops.pool:
                await self.ops.center.dm(message)
            return
        if message.guild and message.guild.id == self.server.id:
            self.ops.index.observe(message)
            # 자기 메시지, 자신이 게시한 앱·웹훅 응답을 다시 역극에 넣지 않는다.
            me = self.user.id if self.user else None
            if me and me in (
                message.author.id,
                message.webhook_id,
                getattr(message, "application_id", None),
            ):
                return
            self.events.signal(message)
            try:
                if await self.ops.message(message):
                    return
            except Exception as exc:
                await self.ops.warn(f"메시지 처리 지연 · {type(exc).__name__}")
                if self.ops.tickets.valid(message.channel):
                    return
            await self.rp.engine.message(message)
        # 새 댓글은 이미 통과한 글에서만 확인한다. 자동으로 AI를 호출하지 않는다.
        approved = self.service.passed.get(message.channel.id)
        if not approved or approved.end_id is not None or not message.guild:
            return
        thread = self.forum_thread(message.guild.id, message.channel.id)
        if (
            thread
            and message.id != thread.id
            and author_comment(message, thread.owner_id)
        ):
            await self.check_post_change(thread)

    async def on_guild_channel_delete(self, channel):
        if channel.guild.id != self.server.id:
            return
        await self.ops.index.remove_room(channel.id)
        await self.ops.kb.channel_deleted(channel.id)
        if getattr(channel, "category_id", None) == 1480156101122199754:
            await self.ops.center.bin.forget(channel.id)
            if self.ops.pool:
                await self.ops.center.support.removed(channel.id)
        if self.ops.tickets.valid(channel):
            await self.ops.center.support.removed(channel.id)

    async def on_guild_channel_create(self, channel):
        await self.ops.tickets.new(channel)

    async def on_guild_channel_update(self, before, after):
        await self.ops.index.metadata(after)
        self.ops.kb.discovery.reset()
        if getattr(before,"category_id",None)==1480156101122199754 and after.category_id!=1480156101122199754:
            await self.ops.center.bin.forget(after.id)
        if self.ops.tickets.valid(after):
            await self.ops.tickets.new(after)
            if (
                getattr(before, "category_id", None) != after.category_id
                or not before.permissions_for(after.guild.me).view_channel
            ):
                await self.ops.tickets.recover(only=after.id)

    async def on_raw_reaction_remove(self, payload):
        await reaction(self.events, payload)

    async def on_raw_reaction_add(self, payload):
        await reaction(self.events, payload)
        # 오리진 요청과 일치하는 첫 글을 관리실 운영진이 직접 승인한 경우에 한한다.
        if (
            payload.message_id != payload.channel_id
            or str(payload.emoji) != CHECK
            or payload.channel_id not in self.service.manual
        ):
            return
        thread = self.forum_thread(payload.guild_id, payload.channel_id)
        member = payload.member
        if not thread or not member or member.bot or member.id == thread.owner_id:
            return
        staff = thread.guild.get_channel(self.service.cfg.staff)
        if not (
            staff
            and staff.permissions_for(member).view_channel
            and thread.permissions_for(member).manage_threads
        ):
            return
        try:
            first = await thread.fetch_message(thread.id)
            _, current = await read_application(thread, first)
            if (
                self.service.manual.get(thread.id) == current.signature
                and first.author.id == thread.owner_id
                and await self.service.clear_manual(thread.id)
            ):
                await self.service.grant_review_roles(thread.guild, first)
                await self.ops.application(thread.id, "passed", first.author.id)
        except discord.HTTPException as exc:
            log.warning("오리진 승인 확인 실패 (%s)", exc.code)

    def source_for_message(self, channel_id, message_id):
        # 포럼 첫 글의 메시지 ID는 스레드 ID다. 자료 등록은 부모 포럼 ID를 쓴다.
        if channel_id == message_id:
            thread = self.get_channel(channel_id)
            if isinstance(thread, discord.Thread):
                return thread.parent_id or channel_id
            cached = self.ops.kb.forums.cache.get(channel_id)
            if cached:
                return cached[3]
        return channel_id

    async def on_raw_message_edit(self, payload):
        if payload.guild_id==self.server.id and any(k in payload.data for k in ("content","attachments","embeds")):
            await self.ops.index.remove([payload.message_id],payload.channel_id)
        if payload.guild_id != self.server.id:
            return
        self.ops.kb.history.thread_change(payload.channel_id, modified=True)
        source = self.source_for_message(payload.channel_id, payload.message_id)
        extra = self.ops.cfg.get("sources", {}).get(str(source), {}).get("label")
        if (
            "content" in payload.data
            or (extra in ("기타", "유저사례") and any(k in payload.data for k in ("attachments", "embeds")))
        ):
            self.events.idle_reads.pop(payload.channel_id, None)
            self.ops.kb.discovery.discard({payload.message_id})
            if payload.message_id == payload.channel_id:
                self.ops.kb.forums.forget(payload.channel_id)
            await self.ops.changed(source, mids={payload.message_id})
        if "content" not in payload.data:
            return
        thread = self.forum_thread(payload.guild_id, payload.channel_id)
        if not thread:
            return
        if payload.message_id != thread.id:
            approved = self.service.passed.get(thread.id)
            if not approved or (
                approved.end_id is not None and payload.message_id > approved.end_id
            ):
                return
            author_id = payload.data.get("author", {}).get("id")
            if author_id is not None and str(author_id) != str(thread.owner_id):
                return
        await self.check_post_change(thread)

    async def check_post_deletion(self, payload, deleted):
        if payload.guild_id != self.service.cfg.guild:
            return
        self.ops.kb.history.thread_change(payload.channel_id, modified=True)
        source = payload.channel_id
        if payload.channel_id in deleted:
            source = self.source_for_message(payload.channel_id, payload.channel_id)
            self.ops.kb.forums.forget(payload.channel_id, True)
        await self.ops.changed(source, mids=deleted)
        self.events.idle_reads.pop(payload.channel_id, None)
        self.ops.kb.discovery.discard(deleted)
        self.ops.tickets.deleted(deleted)
        self.ops.center.deleted.update(deleted)
        self.rp.engine.deleted(payload.channel_id, deleted)
        approved = self.service.passed.get(payload.channel_id)
        if not approved or approved.message_ids.isdisjoint(deleted):
            return
        if payload.channel_id in deleted:
            self.service.passed.pop(payload.channel_id, None)
            return
        thread = self.forum_thread(payload.guild_id, payload.channel_id)
        if thread:
            await self.check_post_change(thread)

    async def on_raw_message_delete(self, payload):
        if payload.guild_id==self.server.id: await self.ops.index.remove([payload.message_id])
        await self.check_post_deletion(payload, {payload.message_id})

    async def on_raw_bulk_message_delete(self, payload):
        if payload.guild_id==self.server.id: await self.ops.index.remove(payload.message_ids)
        await self.check_post_deletion(payload, payload.message_ids)

    async def inspect_post(self, interaction: discord.Interaction):
        try:
            self.service.eligible(interaction)
            self.service.quota.check(interaction.user.id, "review")
        except Notice as exc:
            return await respond(interaction, str(exc))
        note = (
            "**어느 등급으로 검사할까요?**\n"
            "하위·중위·상위는 본문과 **원글 작성자의 댓글**을 순서대로 합쳐 서버 지정 AI로 바로 검사해요.\n"
            "**통과 결과와 수정 요청은 이 게시글에 공개돼요.**\n"
            "뒷부분 대화를 빼려면 캐신 마지막에 `[캐신끝]`을 한 줄로 적어 주세요.\n"
            "오리진은 관리실에 링크만 보내요. 2분 안에 등급을 선택해 주세요."
        )
        if not self.service.ai.rules.review:
            note += (
                "\n**캐검 기준 미등록** · 기본 양식만 확인하고 통과하면 ✅를 달아요."
            )
        await interaction.response.send_message(
            note, view=LevelView(self.service, interaction, self.rp), ephemeral=False
        )

    @app_commands.rename(question="내용")
    @app_commands.describe(
        question="궁금한 점을 적어 주세요. 사진이 있다면 볼 부분도 알려 주세요.",
        사진="AI가 확인할 사진 1장 · 기본 비공개 · 개인정보는 가려 주세요 (8MiB 이하)",
        공개="글은 현재 채널에 기본 공유 · 끄면 나만 보기 · 사진은 켜야 함께 게시돼요",
    )
    async def ask(
        self,
        interaction: discord.Interaction,
        question: app_commands.Range[str, 1, 1000],
        사진: discord.Attachment | None = None,
        공개: bool | None = None,
    ):
        if interaction.guild_id != self.server.id:
            return await respond(interaction, "서버 안에서 질문해 주세요.")
        if not question.strip():
            return await respond(
                interaction, "질문 내용을 입력해 주세요.", personal=True
            )
        try:
            self.service.quota.check(interaction.user.id, "qa")
        except Notice as exc:
            return await respond(interaction, str(exc), personal=True)
        await self.ops.school(
            interaction,
            question=question,
            attachment=사진,
            publish=공개 if 공개 is not None else 사진 is None,
        )

    async def report_error(self, interaction, error):
        cause = getattr(error, "original", error)
        if (
            isinstance(cause, discord.HTTPException)
            and cause.status == 429
            and not interaction.response.is_done()
        ):
            log.warning("Discord 명령 처리 제한 · HTTP 429 · 즉시 추가 응답 생략")
            return
        if isinstance(cause, discord.InteractionResponded) or (
            isinstance(cause, discord.HTTPException) and cause.code in (10062, 40060)
        ):
            log.warning(
                "Discord 응답 만료 또는 중복 · 코드 %s", getattr(cause, "code", 40060)
            )
            return
        message = error_text(cause)
        if (
            interaction.response.type
            == discord.InteractionResponseType.deferred_channel_message
        ):
            await interaction.edit_original_response(
                content=message, allowed_mentions=NO_PINGS
            )
        else:
            name = getattr(getattr(interaction, "command", None), "name", None)
            public = {"검사", "질문", "역극", "종료", "기억", "요금", "무료진단"}
            await respond(interaction, message, personal=name not in public)


def make_web(bot):
    async def live(_request):
        return web.Response(text="alive")

    async def ready(request):
        ok = bot.connected and bot.is_ready() and not bot.is_closed()
        # 상태 URL은 메모리만 확인한다. Render의 재시작과 게이트웨이 재연결을 분리한다.
        traffic = getattr(bot, "traffic", None)
        edge = getattr(traffic, "edge_until", 0.0) > time.monotonic()
        limited = edge or (not ok and getattr(traffic, "login_limited", False))
        if edge:
            ok = False
        connecting = (
            not ok
            and not bot.is_closed()
            and (
                getattr(traffic, "logging_in", False)
                or getattr(traffic, "gateway_pending", False)
            )
        )
        healthy = ok or ((limited or connecting) and request.path != "/readyz")
        headers = {"Cache-Control": "no-store"}
        if edge and request.path == "/readyz":
            headers["Retry-After"]=str(max(1,int(traffic.edge_until-time.monotonic()+0.999)))
        return web.Response(
            status=200 if healthy else 503,
            text="ready"
            if ok
            else "discord-limited"
            if limited
            else "connecting"
            if connecting
            else "offline",
            headers=headers,
        )

    app = web.Application()
    app.router.add_get("/", ready)
    app.router.add_get("/healthz", ready)
    app.router.add_get("/readyz", ready)
    app.router.add_get("/livez", live)
    if getattr(bot, "rp", None) and bot.rp.pay:
        bot.rp.pay.mount(app)
    return app


async def run_discord(bot, token):
    """정상 종료 신호가 오면 기존 finally 경로를 거쳐 소유한 이벤트 처리권을 돌려준다."""
    loop = asyncio.get_running_loop()
    current = asyncio.current_task()
    stopping = False

    def stop():
        nonlocal stopping
        if not stopping:
            stopping = True
            current.cancel()

    installed = False
    try:
        loop.add_signal_handler(signal.SIGTERM, stop)
        installed = True
    except (NotImplementedError, RuntimeError, ValueError):
        pass
    try:
        try:
            traffic = getattr(bot,"traffic",None)
            if isinstance(traffic,DiscordTraffic) and await traffic.in_effect():
                log.error("Discord 로그인 중단 · 웹 상태만 유지 · 기존 만료 연장 없음")
                await asyncio.Event().wait()
                return
            log.info("Discord R26 · 로그인 시작 · 예약 없이 1회")
            await bot.start(token)
        except (discord.HTTPException, discord.RateLimited):
            if not getattr(getattr(bot, "traffic", None), "login_limited", False):
                raise
            # 실패한 인증 세션을 정리한다. 웹 서버만 유지해 프로세스 재시작에 따른
            # 로그인 폭주를 막는다. 타이머·재접속 작업은 없고 SIGTERM으로 종료된다.
            await bot.http.close()
            log.error(
                "Discord 인증 제한 · 로그인 중단 · 웹 상태만 유지 · "
                "제한 해제 후 Render에서 Restart service를 한 번 실행하세요."
            )
            await asyncio.Event().wait()
    except asyncio.CancelledError:
        if not stopping:
            raise
        log.info("종료 신호 수신 · 이벤트 처리권 반환")
    finally:
        if installed:
            loop.remove_signal_handler(signal.SIGTERM)


async def offline_check():
    """실제 토큰, 외부 API, DB를 사용하지 않고 동일한 초기화 경로를 확인한다."""
    from discord_traffic import _source_schema, _notice_schema
    from operations import answer_sources, thread_search, relevance
    if not all(callable(fn) for fn in (answer_sources.references, thread_search.inspect_thread, relevance.focus_words)):
        raise ValueError("질문 검색 모듈 경로를 확인해 주세요.")
    from operations.policy import BOOK, RULES
    from operations.quarantine import Quarantine
    cfg = Config("offline", "", 1, 2, 3, 4, openrouter_key="offline")
    async with aiohttp.ClientSession() as session:
        service = Service(cfg, AI(session, "", cfg.model, Rules.load()))
        rp = Roleplay(service, Options("", {18: "학교"}), None)
        try:
            async with AcademyBot(service, rp) as bot:
                commands = [cmd.to_dict(bot.tree) for cmd in bot.tree.get_commands(guild=bot.server)]
                if not BOOK or not RULES or not isinstance(bot.ops.center.bin, Quarantine):
                    raise ValueError("운영 규정·삭제 대기 모듈 확인 실패")
                if not _notice_schema(commands) or not _source_schema(commands) or not {"운영", "자동화", "질문", "엘라시온"} <= {cmd["name"] for cmd in commands}:
                    raise ValueError("명령어 버전이 일치하지 않아요. R26 파일 구성을 확인하세요.")
                if not any(opt["name"]=="자율운영" for cmd in commands if cmd["name"]=="자동화" for opt in cmd["options"]):
                    raise ValueError("자율운영 명령어가 없어요. operations/center.py를 확인하세요.")
                from operations import archive,blueprint,outreach
                if not any(sub["name"]=="범위" for cmd in commands if cmd["name"]=="자동화" for opt in cmd["options"] if opt["name"]=="자율운영" for sub in opt["options"]):
                    raise ValueError("자율운영 범위 옵션을 찾을 수 없어요.")
                make_web(bot)
                log.info("Academy R26 · 오프라인 점검 통과 · 명령어 %d개 · Discord 접속 없음", len(commands))
        finally:
            await rp.close()


async def main():
    cfg = Config.load()
    rules = Rules.load()
    if not rules.review:
        log.warning("캐검 기준이 비어 있어 기본 양식만 검사합니다.")
    if not rules.qa:
        log.warning("질문 기준 미등록 · 공개 세계관과 서버 자료를 사용합니다.")
    async with aiohttp.ClientSession() as session:
        service = Service(cfg, AI(session, cfg.api_key, cfg.model, rules))
        opts = Options.startup(cfg)
        rp = await Roleplay.open(service, opts)
        # 생성자나 웹 포트 준비 중 예외가 나도 이미 연 DB 풀을 닫는다.
        async with AsyncExitStack() as stack:
            stack.push_async_callback(rp.close)
            if cfg.api_key and not rp.db:
                log.warning("지갑 잠김 · 유료 GPT를 쓰려면 Supabase DATABASE_URL을 확인하세요.")
            bot = await stack.enter_async_context(AcademyBot(service, rp))
            runner = web.AppRunner(make_web(bot), access_log=None)
            stack.push_async_callback(runner.cleanup)
            stack.push_async_callback(bot.ops.close)
            stack.push_async_callback(bot.traffic.close)
            stack.push_async_callback(bot.events.close)
            await runner.setup()
            await web.TCPSite(runner, "0.0.0.0", cfg.port).start()
            await run_discord(bot, cfg.token)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    logging.getLogger("discord").setLevel(logging.WARNING)

    try:
        asyncio.run(offline_check() if "--check" in sys.argv[1:] else main())
    except (ValueError, FileNotFoundError) as exc:
        sys.exit(f"설정 확인 · {exc}")
    except discord.LoginFailure:
        sys.exit("DISCORD_TOKEN을 확인하세요. Discord Bot 메뉴의 토큰이 필요합니다.")
    except discord.PrivilegedIntentsRequired:
        sys.exit("Discord Bot 메뉴에서 MESSAGE CONTENT INTENT를 켜고 저장하세요.")
    except discord.Forbidden:
        sys.exit("GUILD_ID, 서버 초대 상태와 applications.commands 권한을 확인하세요.")
    except discord.HTTPException as exc:
        log.error(
            "Discord HTTP 오류 · HTTP %s · Discord 코드 %s",
            exc.status,
            exc.code,
        )
        sys.exit(1)
    except KeyboardInterrupt:
        pass
